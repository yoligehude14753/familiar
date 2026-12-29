# 模型调用失败的分类和给用户看的说明：连不上服务商 / 出口代理不通 / key 不对 / 额度用完 / 服务商限制地区 / 请求太频繁 / 模型名不对 / 超时 / 服务商出错。
# 原始错误（HTTP 状态 + 上游回包前 500 字、异常类型）只供内部分型和日志使用，不返回给客户端。设置 › 模型「测试」和聊天里的回合出错都用这里。
# 用法：kind = classify(status, text)；info = explain(exc_or_text, lang) -> {kind, message, detail}
from __future__ import annotations

import re

_BASE_KINDS = ("connect", "proxy", "auth", "quota", "region", "forbidden", "rate", "model", "timeout", "network", "upstream", "bad_request", "config", "unknown",
         "credential_missing", "credential_unreadable",
         "paid_fallback_needs_ok", "vision", "image", "address", "source_gone", "plain_http", "too_long", "context", "empty_reply",
         "resource_lease_unavailable", "resource_lease_unknown")

# 回包里的关键词（小写匹配）；顺序有意义：地区限制和额度先于泛泛的 403 / 429 / 400
_REGION = re.compile(r"unsupported_country|country,? region,? or territory|not available in your (country|region)|location is not supported|"
                     r"request not allowed|unsupported.region|region.{0,20}not supported|not supported in your (country|region)")
_QUOTA = re.compile(r"insufficient_quota|exceeded your current quota|insufficient[ _]balance|credit balance is too low|billing|arrearage|"
                    r"余额不足|欠费|quota exceeded|resource_exhausted|out of credits|payment required|daily_limit|total_limit")
_AUTH = re.compile(r"invalid[ _]api[ _]key|incorrect api key|api key not valid|valid api key|invalid x-api-key|authentication|unauthori[sz]ed|"
                   r"invalid_token|token is invalid|missing authentication|no api key|api key.{0,20}(invalid|expired|disabled)|permission_denied")
_MODEL = re.compile(r"model_not_found|model not found|does not exist|no such model|unknown model|invalid model|model .{0,40}not (exist|found|supported)")
_RATE = re.compile(r"rate.?limit|too many requests|rate_limited|请求过于频繁")
_IMAGE = re.compile(r"image|vision|multi.?modal|图片|图像|视觉")
# 上下文超长：各家说法。前半段照搬 pi（@earendil-works/pi-ai 1.6.0 dist/utils/overflow.js 的 OVERFLOW_PATTERNS，MIT 许可），
# 改三处：GitHub Copilot 的「exceeds the limit of N」太宽（额度、请求数上限也这么说），收窄成「token count of N exceeds the limit of N」；
# Cerebras 的「400/413 status code (no body)」pi 只在 provider 是 cerebras 时认，我们分不出来源，不收；
# 「文字以 413 开头就算」那条不收：光秃秃的 413 多半是图太大，见 is_context_overflow。
# 后半段是我们原有的规则（vLLM / llama.cpp 的 maximum context length、n_ctx、百炼 Range of input length、中文说法），
# 原来的「context length / window / size」「exceeds the max」过宽，收窄成要带超出 / 上限之类的字眼。
_CONTEXT_PI = (
    r"prompt (?:is )?too long",  # Anthropic、z.ai
    r"prompt exceeds max length",  # z.ai 国内端点
    r"request_too_large",  # Anthropic 请求字节数超限（HTTP 413）
    r"input is too long for requested model",  # Amazon Bedrock
    r"exceeds the context window",  # OpenAI（Completions 与 Responses）
    r"exceeds (?:the )?(?:model'?s )?maximum context length(?: of [\d,]+ tokens?|\s*\([\d,]+\))",  # OpenAI 风格代理（LiteLLM）
    r"context window exceeded",  # LiteLLM 调用前检查（ContextWindowExceededError）
    r"input token count.*exceeds the maximum",  # Google Gemini
    r"maximum prompt length is \d+",  # xAI Grok
    r"reduce the length of the messages",  # Groq
    r"maximum context length is \d+ tokens",  # OpenRouter（多数后端）
    r"exceeds (?:the )?maximum allowed input length of [\d,]+ tokens?",  # OpenRouter / Poolside
    r"input \(\d+ tokens\) is longer than the model'?s context length \(\d+ tokens\)",  # Together AI
    r"token count of [\d,]+ exceeds the limit of \d+",  # GitHub Copilot（pi 原式 exceeds the limit of \d+，收窄）
    r"exceeds the available context size",  # llama.cpp server
    r"greater than the context length",  # LM Studio
    r"context window exceeds limit",  # MiniMax
    r"exceeded model token limit",  # Kimi For Coding
    r"too large for model with \d+ maximum context length",  # Mistral
    r"prompt has [\d,]+ tokens?, but the configured context size is [\d,]+ tokens?",  # DS4 server
    r"model_context_window_exceeded",  # z.ai 非标准 finish_reason 当错误文字回来
    r"prompt too long; exceeded (?:max )?context length",  # Ollama
    r"range of input length should be",  # DashScope / Qwen
    r"context[_ ]length[_ ]exceeded",  # 通用
    r"too many tokens",  # 通用（Bedrock 限流也说 Too many tokens，靠下面 _NOT_CONTEXT 排除）
    r"token limit exceeded",  # 通用
)
_CONTEXT_OURS = (
    r"maximum context length",  # vLLM / llama.cpp
    r"(?:exceed|\bover\b|larger than|longer than|greater than|beyond).{0,40}\bcontext (?:length|window|size)",
    r"\bcontext (?:length|window|size).{0,40}(?:exceed|limit|too (?:long|large|small))",
    r"exceeds? the (?:model'?s? )?(?:context|maximum (?:context|input|prompt|token|length|number of tokens))",
    r"input is too long", r"too many input tokens", r"range of input length", r"n_ctx",
    r"上下文.{0,6}(?:超|过长|长度)", r"输入.{0,6}过长",
)
_CONTEXT = re.compile("|".join(_CONTEXT_PI + _CONTEXT_OURS), re.I | re.M)
# 带这些字眼的不是超长，是限流 / 服务不可用（照 pi 的 NON_OVERFLOW_PATTERNS，另加 Bedrock 的 throttling）；
# 额度、鉴权的说法也排除，交给后面的 quota / auth 规则
_NOT_CONTEXT = re.compile(r"throttl|please wait before|service unavailable|^(?:throttling error|service unavailable):", re.I | re.M)


def is_context_overflow(status: int | None, text: str = "") -> bool:
    """HTTP 400 / 413 / 422 且回包说的是超出上下文。限流、额度、鉴权的说法不算。
    光秃秃的 413（如 Request Entity Too Large）不算：多半是图太大，交给后面的 image / bad_request，别走裁历史重试。"""
    if status not in (400, 413, 422):
        return False
    t = (text or "").lower()
    if _NOT_CONTEXT.search(t) or _RATE.search(t) or _QUOTA.search(t) or _AUTH.search(t):
        return False
    return bool(_CONTEXT.search(t))


MESSAGES: dict[str, dict[str, str]] = {
    "connect": {"zh": "连不上模型来源{host}。", "en": "Couldn't reach the provider{host}."},
    "connect_foreign": {"zh": "连不上模型来源{host}。服务器在国内时，海外模型来源要经出口代理才能连上，请让服务器管理员配置出口代理。",
                        "en": "Couldn't reach the provider{host}. If the server is in mainland China, overseas providers need an egress proxy; ask the server admin to set one up."},
    "connect_proxied": {"zh": "经出口代理也连不上模型来源{host}，请稍后再试，或检查 API 地址。",
                        "en": "Couldn't reach the provider{host} even through the egress proxy. Try again later or check the API address."},
    "proxy": {"zh": "服务器的出口代理没有连上，暂时连不了海外模型来源{host}。请让服务器管理员检查出口代理。",
              "en": "The server's egress proxy is down, so overseas providers{host} can't be reached right now. Ask the server admin to check it."},
    "auth": {"zh": "API key 不对或已失效，请检查后重新填写。", "en": "The API key is wrong or no longer valid. Check it and enter it again."},
    "quota": {"zh": "这个账号的额度用完了或余额不足，请到模型来源那里充值或换一个 key。",
              "en": "This account is out of quota or credit. Top up with the provider or use another key."},
    "region": {"zh": "模型来源限制了服务器所在的地区，不给这里用。服务器在国内时需要经出口代理访问。",
               "en": "The provider doesn't serve the region the server is in. A server in mainland China needs to go through an egress proxy."},
    "forbidden": {"zh": "模型来源拒绝了这个请求：可能是地区限制，也可能是这个 key 没有权限。",
                  "en": "The provider refused the request. It may be a region restriction, or the key may not have permission."},
    "rate": {"zh": "请求太频繁，模型来源暂时限流了，稍等一会儿再试。", "en": "Too many requests; the provider is rate-limiting. Wait a moment and try again."},
    "model": {"zh": "模型来源那里没有这个模型名，请检查模型名是否填对。", "en": "The provider doesn't have this model. Check the model name."},
    "timeout": {"zh": "模型来源{host}很久没有回应，请稍后再试。", "en": "The provider{host} took too long to respond. Try again later."},
    "network": {"zh": "和模型来源{host}的连接中途断了，请再试一次。", "en": "The connection to the provider{host} dropped. Try again."},
    "upstream": {"zh": "模型来源那边出错了，请稍后再试。", "en": "The provider had an error. Try again later."},
    "empty_reply": {"zh": "这次没有收到回复，请重试。", "en": "No reply was received. Please try again."},
    "bad_request": {"zh": "模型来源没有接受这个请求，可能是 API 地址或模型名不对。", "en": "The provider rejected the request; the API address or model name may be wrong."},
    "too_long": {"zh": "这一轮的内容太多，删掉较早的消息后仍放不进模型一次能读的长度，这次没有发给模型。可以发 /compact 整理较早的对话、把太长的内容分几次发，或开一个新对话。",
                 "en": "This turn is too long: even after leaving out earlier messages it doesn't fit what the model can read at once, so it wasn't sent. "
                       "Send /compact to condense earlier messages, split long content into several messages, or start a new chat."},
    "config": {"zh": "还没有可用的模型。到 设置 › 模型 › 添加模型来源：填模型来源的 API key，或输入朋友分享的算力链接。",
               "en": "No model is available yet. In Settings › Models › Add a model source, enter a provider's API key or a code a friend shared."},
    "verify_failed": {"zh": "模型验证失败，请检查模型设置。", "en": "Model verification failed. Check the model settings."},
    "verify_timeout": {"zh": "验证超时，请稍后重试。", "en": "Verification timed out. Try again later."},
    "save_failed": {"zh": "无法保存模型设置，请检查 Agent Computer 的存储空间和写入权限。", "en": "Could not save model settings. Check free space and write access on the Agent Computer."},
    "sync_failed": {"zh": "模型设置已保存，但尚未生效。请重新检查模型。", "en": "The settings were saved but have not taken effect. Check the model again."},
    "start_failed": {"zh": "引擎启动失败，请检查 Agent Computer 上的引擎。", "en": "The engine failed to start. Check it on the Agent Computer."},
    "startup": {"zh": "引擎没能启动。", "en": "The engine failed to start."},
    "busy": {"zh": "已经有别的引擎在运行，等它停下来再试", "en": "Another engine is running. Wait for it to stop."},
    "vram": {"zh": "显存不足，请换用较小的模型。", "en": "There is not enough GPU memory. Choose a smaller model."},
    "no_chat_model": {"zh": "引擎没有可聊天的模型", "en": "The engine has no chat model."},
    "ambiguous_target": {"zh": "请选择要接入的模型。", "en": "Choose a model to connect."},
    "install_failed": {"zh": "引擎安装失败，请重新检查安装条件。", "en": "Installation failed. Check the installation requirements."},
    "install_start_failed": {"zh": "无法开始安装，请检查 Agent Computer 的安装条件。", "en": "Could not start installation. Check the Agent Computer’s installation requirements."},
    "credential_missing": {"zh": "还没填写这个来源的 API key，请先填写。", "en": "Enter the API key for this source."},
    "credential_unreadable": {"zh": "无法读取已保存的 API key，请重新填写。", "en": "The saved API key could not be read. Enter it again."},
    "unknown": {"zh": "模型调用没有成功，请稍后再试。", "en": "The model call didn't succeed. Try again later."},
    "resource_lease_unavailable": {"zh": "共享模型暂时不可用，请稍后再试。这次请求没有发出。", "en": "The shared model is unavailable. Your request was not sent. Try again later."},
    "resource_lease_unknown": {"zh": "请求已发出，但连接中断了。请先查看对话，确认是否已有回复。", "en": "The connection dropped after your request was sent. Check the chat for a reply before trying again."},
    "vision": {"zh": "模型服务的看图部分出错了（模型服务的图片编码器没起来），这一轮没做成。去掉这张图重试：再发一次就只送文字，这张图不会再带给它；"
                     "有别的模型来源时会自动改用，或等模型服务恢复（一般重启它就好）。",
               "en": "The model service's image reader failed (its image encoder didn't start), so this turn didn't go through. "
                     "Retry without the image: send again and only the text goes, this image won't be sent to it again. "
                     "Another model source is used automatically if you have one, or wait for the model service to recover (restarting it usually fixes this)."},
    "image": {"zh": "这个模型没收下这张图（它可能看不了图，或者图太大），这一轮没做成。去掉这张图重试：再发一次就只送文字，这张图不会再带给它；"
                    "要它看图，到 设置 › 模型 换一个能看图的来源。",
              "en": "This model didn't accept the image (it may not read images, or the image is too large), so this turn didn't go through. "
                    "Retry without the image: send again and only the text goes, this image won't be sent to it again. "
                    "To have images read, switch to a source that can read images in Settings › Models."},
    "address": {"zh": "模型来源那里找不到这个接口，API 地址可能写错了：很多模型来源的地址要以 /v1 结尾（例如 https://…/v1）。",
                "en": "The provider has no endpoint at this address, so the API address may be wrong. Many providers' addresses end in /v1 (e.g. https://…/v1)."},
    "context": {"zh": "这次要带的内容超过了这个模型一次能读的长度。已经按它的长度删掉较早的对话再试过，还是放不下：开个新会话，或换一个能读更长内容的来源。",
                "en": "This request is longer than the model can read at once. Older parts of the chat were already dropped to fit and it still didn't fit: "
                      "start a new chat, or switch to a source that can read longer input."},
    "source_gone": {"zh": "这个模型来源刚被删掉或改了地址，这次没有用它。再发一次就按新的设置走。",
                    "en": "This model source was just removed or its address changed, so it wasn't used this time. Send again to use the new settings."},
    "plain_http": {"zh": "这个地址是 http://，key 和对话内容会明文经过公网，路上的人都能看到。能用 https:// 就换成 https://；确定要用这个地址，再确认一次。",
                   "en": "This address is http://, so your key and conversations cross the internet unencrypted and anyone along the way can read them. "
                         "Use https:// if you can; confirm again if you're sure about this address."},
    "upstream_models_not_found": {"zh": "这个地址没有提供模型列表，请检查地址或手动填写模型名。",
                                  "en": "No model list is available at this address. Check the address or enter a model name manually."},
    "upstream_models_empty": {"zh": "这个来源没有返回可用模型，可以手动填写模型名。",
                              "en": "This source returned no available models. Enter a model name manually."},
    "upstream_models_invalid_json": {"zh": "无法读取模型列表，请检查 API 地址或手动填写模型名。",
                                     "en": "Could not read the model list. Check the API address or enter a model name manually."},
    "upstream_models_no_list": {"zh": "这个来源没有提供模型列表，可以手动填写模型名。",
                                "en": "This source did not provide a model list. Enter a model name manually."},
    "paid_fallback_needs_ok": {"zh": "主力模型「{primary}」现在用不了：{reason}要改用你自己的付费来源「{source}」吗？会按你的 key 计费；选一次就记住。",
                               "en": "Your main model \"{primary}\" isn't working right now: {reason} Switch to your own paid source \"{source}\"? "
                                     "It's billed to your key; your choice is remembered."},
}


def classify(status: int | None, text: str = "") -> str:
    """按 HTTP 状态和上游回包判断类型。没有状态码时只看文字（异常类型名、错误串）。"""
    sk = share_kind(text)
    if sk:
        return sk
    t = (text or "").lower()
    if status is not None and status >= 400:
        from ..base.image_fit import vision_error

        if vision_error(t):
            return "vision"
        if is_context_overflow(status, t):
            return "context"
    if status == 401:
        return "auth"
    if _REGION.search(t):
        return "region"
    if status == 402 or _QUOTA.search(t):
        return "quota"
    if _AUTH.search(t):
        return "auth"
    if status == 403:
        return "forbidden"
    if status == 429 or _RATE.search(t):
        return "rate"
    if _MODEL.search(t):
        return "model"
    if status == 404:  # 回包没说模型不存在：多半是地址缺了 /v1 或写错了，不说成模型名不对
        return "address"
    if status in (400, 413, 415, 422) and _IMAGE.search(t):
        return "image"
    if status in (408, 504):
        return "timeout"
    if status is not None and status >= 500:
        return "upstream"
    if status is not None and 400 <= status < 500:
        return "bad_request"
    if re.search(r"proxyerror|socks", t):
        return "connect"
    if re.search(r"connecttimeout|connecterror|连不上|name or service not known|nodename nor servname|connection refused", t):
        return "connect"
    if re.search(r"readtimeout|writetimeout|pooltimeout|timeouterror|timed out", t):
        return "timeout"
    if re.search(r"remoteprotocolerror|readerror|writeerror|connection reset|incomplete chunked", t):
        return "network"
    if re.search(r"没有 provider|token 文件不存在", t):
        return "config"
    return "unknown"


# 共享算力中继的错误（proto/share-relay.md「错误」：{"error":{"code","message","type":"familiar_share"}}；流里中途的错误是同样的对象，
# 经 str() 后是单引号）：按 code 归类，不当成服务商的限流 / 欠费 / 出错，说清楚是朋友的共享怎么了、接下来能做什么
_SHARE_CODE = re.compile(r"""["']code["']\s*:\s*["'](\w+)["']""")
_SHARE_AHEAD = re.compile(r"""["']ahead["']\s*:\s*(\d+)""")
SHARE_CODES = {
    "busy": "share_busy", "daily_limit": "share_daily", "device_daily_limit": "share_daily", "total_limit": "share_total",
    "kicked": "share_kicked", "revoked": "share_revoked", "expired": "share_expired", "invalid_token": "share_invalid",
    "owner_offline": "share_offline", "owner_limit": "share_owner_busy", "owner_error": "share_owner_error", "owner_timeout": "share_owner_error",
    "too_large": "share_too_large",
}
KINDS = _BASE_KINDS + tuple(dict.fromkeys(SHARE_CODES.values())) + ("share_short", "share_owner_no_model", "share_relay_down", "share_error", "share_background", "no_source", "share_module_off",
                                                             "bg_paid_off", "bg_paid_cap", "share_reserved")
_GO = {"zh": "或到 设置 › 模型 换个来源。", "en": "or switch sources in Settings › Models."}
MESSAGES.update({
    "share_busy": {"zh": "朋友的共享正忙：同时在用的人满了，排了一会儿队还没轮到。稍后再发，" + _GO["zh"],
                   "en": "Your friend's shared compute is busy: all its slots are taken and your turn didn't come up while waiting. Try again shortly, " + _GO["en"]},
    "share_daily": {"zh": "朋友分享给你的今日额度用完了，明天 0 点恢复。现在要接着用，可以到 设置 › 模型 换个来源。",
                    "en": "Today's allowance from your friend's share is used up; it resets at midnight (Beijing time). To keep going now, switch sources in Settings › Models."},
    "share_total": {"zh": "朋友分享给你的额度已经用完了。可以请对方加额度，" + _GO["zh"],
                    "en": "The allowance your friend shared with you is used up. Ask them to add more, " + _GO["en"]},
    "share_kicked": {"zh": "分享方已把你移出这个共享，不能再用对方的算力了。可以到 设置 › 模型 换个来源。",
                     "en": "The person sharing removed you from this share, so you can't use their compute anymore. Switch sources in Settings › Models."},
    "share_revoked": {"zh": "分享方已停止这个共享，不能再用对方的算力了。可以到 设置 › 模型 换个来源。",
                      "en": "The person sharing stopped this share, so you can't use their compute anymore. Switch sources in Settings › Models."},
    "share_expired": {"zh": "这个共享已过期。可以请对方重新分享，" + _GO["zh"], "en": "This share has expired. Ask them to share again, " + _GO["en"]},
    "share_invalid": {"zh": "这个共享已失效，要重新输入口令，" + _GO["zh"], "en": "This share is no longer valid. Enter the code again, " + _GO["en"]},
    "share_offline": {"zh": "分享方现在不在线（对方电脑上的 Familiar 没开或断网了）。等对方上线再试，" + _GO["zh"],
                      "en": "The person sharing is offline right now (Familiar isn't running on their computer, or it lost its connection). Try again when they're back, " + _GO["en"]},
    "share_owner_busy": {"zh": "分享方那边的模型正忙，稍后再试，" + _GO["zh"],
                         "en": "The sharer's model is busy on their side. Try again later, " + _GO["en"]},
    "share_short": {"zh": "朋友分享给你的额度剩得不多，不够这次请求（这一轮要带的内容比较多）。可以请对方加额度，或开个新会话少带些内容，" + _GO["zh"],
                    "en": "What's left of your friend's share isn't enough for this request (this turn carries a lot of context). Ask them to add more, start a new chat with less context, "
                          + _GO["en"]},
    "share_owner_error": {"zh": "分享方那边出错了或没有回应，稍后再试，" + _GO["zh"],
                          "en": "The sharer's side had an error or didn't respond. Try again later, " + _GO["en"]},
    "share_relay_down": {"zh": "共享通道暂时不可用，请稍后再试，" + _GO["zh"],
                         "en": "The sharing service is unavailable. Try again later, " + _GO["en"]},
    "share_owner_no_model": {"zh": "分享方那台电脑现在没有能用的模型，对方的模型恢复前用不了这份共享，" + _GO["zh"],
                             "en": "The sharer's computer has no working model right now, so this share can't be used until theirs is back. Meanwhile, " + _GO["en"]},
    "share_too_large": {"zh": "这次的内容太大，朋友的共享收不下（上限 1 MB）。带了图的话，再发一次会去掉图、只送文字；也可以少带些附件再试。",
                        "en": "This request is too large for your friend's share (1 MB limit). If it had images, send again and only the text goes; "
                              "or send fewer attachments and try again."},
    "share_error": {"zh": "朋友的共享这次没能用上，稍后再试，" + _GO["zh"], "en": "Your friend's shared compute didn't work this time. Try again later, " + _GO["en"]},
    "share_background": {"zh": "这一轮是在兑换朋友的共享算力之前开始的，不改用朋友的额度；重新发一条消息就会用上。",
                         "en": "This turn started before the friend's shared compute was added, so it won't switch to it. Send a new message to use it."},
    "share_module_off": {"zh": "「用别人的共享算力」这个模块关了，朋友的共享现在用不了。要接着用就打开它，" + _GO["zh"],
                         "en": "The \"Use shared compute\" module is off, so your friend's share can't be used. Turn it back on to keep using it, " + _GO["en"]},
    # 后台调用被挡（pam.background.filter_chain）：这些不是出错，是按设置停着（T-066 / T-076）
    "bg_paid_off": {"zh": "后台没有用你的付费 key：「后台也用付费 key」没打开，这件后台的事先停着。要后台也用，到 设置 › 模型 打开。",
                    "en": "Background tasks don't use your paid key: \"Background tasks use paid keys too\" is off, so this background task is on hold. "
                          "Turn it on in Settings › Models to let them."},
    "bg_paid_cap": {"zh": "后台今天在付费 key 上已经用到每日上限，先停到明天 0 点再接着。要多用，到 设置 › 模型 调高上限。",
                    "en": "Background tasks have reached today's limit on your paid key, so they're paused until midnight. Raise the limit in Settings › Models to allow more."},
    # 两种情况同一个类型（主动工单的「等算力」认这个名字）：闲时的活不用朋友的（llm.IDLE_NO_SHARE），或朋友的余量只剩给对话留的
    "share_reserved": {"zh": "朋友共享的算力我只拿来回你说的话、做你交给我的事：闲时的整理和我自己的常驻目标不用它，额度只剩给对话留的那部分时别的后台事也先停。"
                             "有了自己的模型或额度恢复后我再接着做。",
                       "en": "I only use your friend's shared compute for what you say to me and what you hand me. Idle work like organizing and my own standing goals "
                             "doesn't use it, and when only the part kept for your chats is left, other background tasks pause too. I'll pick them up once "
                             "you have your own model or the allowance comes back."},
    "no_source": {"zh": "现在没有能用的模型来源：平台模型已停用，其余来源暂时都用不了（各来源的状态见 设置 › 模型）。到那里打开平台模型或换个来源。",
                  "en": "No model source is available: the platform model is turned off and the other sources can't be used right now (see each one's status in Settings › Models). "
                        "Turn the platform model back on or switch sources there."},
})
WAIT_NOTES = {
    None: {"zh": "朋友的共享正忙（同时在用的人满了），正在排队，稍等…", "en": "Your friend's shared compute is busy (all slots taken). Waiting in line…"},
    0: {"zh": "朋友的共享正忙，你排在下一个，稍等…", "en": "Your friend's shared compute is busy. You're next in line…"},
    "n": {"zh": "朋友的共享正忙，前面还有 {n} 人，稍等…", "en": "Your friend's shared compute is busy. {n} ahead of you in line…"},
}
# 共享请求卡在路上、等了 llm.SHARE_HEAD_S 秒一块数据都没收到，收掉重发时状态行上的一句（agent._wait_note）
RESEND_NOTE = {"zh": "通道有点慢，正在重新发出…", "en": "The channel is slow. Sending again…"}


# 排在前面的共享来源没用上、这条回复换了来源答（S13）：回复上方的一句话，「{name}」是共享来源（分享方的名字），{used} 是实际答的来源
FALLBACK_REASONS = {
    "busy": {"zh": "正忙（同时在用的人满了）", "en": "is busy (all slots are taken)"},
    "daily_limit": {"zh": "今天的额度用完了", "en": "is out of today's allowance"},
    "device_daily_limit": {"zh": "今天给你的额度用完了", "en": "is out of your allowance for today"},
    "total_limit": {"zh": "分享的额度用完了", "en": "is out of allowance"},
    "owner_limit": {"zh": "剩下的额度不够这次请求（或分享方那边正忙）", "en": "doesn't have enough allowance left for this request (or the sharer is busy)"},
    "kicked": {"zh": "已把你移出共享", "en": "removed you from the share"},
    "revoked": {"zh": "已停止共享", "en": "stopped sharing"},
    "expired": {"zh": "的共享已过期", "en": "has expired"},
    "invalid_token": {"zh": "的共享已失效", "en": "is no longer valid"},
    "owner_offline": {"zh": "现在不在线", "en": "is offline"},
    "owner_error": {"zh": "那边出错了或没有回应", "en": "had an error or didn't respond"},
    "owner_timeout": {"zh": "那边没有回应", "en": "didn't respond"},
    "too_large": {"zh": "收不下这么大的请求", "en": "can't take a request this large"},
    "relay_down": {"zh": "的共享通道暂时不可用", "en": "is unavailable because the sharing service is down"},
    None: {"zh": "暂时用不了", "en": "isn't available right now"},
}
FALLBACK_NOTE = {"zh": "共享来源「{name}」{reason}，这条改用「{used}」回答", "en": "Shared source “{name}” {reason}, so {used} answered this one"}


def fallback_note(code: str | None, name: str, used: str, lang: str = "zh") -> str:
    r = FALLBACK_REASONS.get(code) or FALLBACK_REASONS[None]
    t = FALLBACK_NOTE.get(lang) or FALLBACK_NOTE["zh"]
    return t.format(name=name, reason=r.get(lang) or r["zh"], used=used)


def share_code(text: str | None) -> str | None:
    """中继错误码（busy / kicked / owner_offline …）；不是中继的错误返回 None。"""
    t = text or ""
    if "familiar_share" not in t:
        return None
    m = _SHARE_CODE.search(t)
    return m.group(1) if m else None


def share_ahead(text: str | None) -> int | None:
    """中继 busy 回包里的排队位置（前面还有几个在等）；旧中继不给。"""
    m = _SHARE_AHEAD.search(text or "")
    return int(m.group(1)) if m else None


# owner_limit 是分享方 Core 回的 429（compute_share/forward.py、store.py），中继带着它给的原因码 reason：按码分开说，别都说成「正忙或额度满了」；不读原话
_SHARE_REASON = re.compile(r"""["']reason["']\s*:\s*["'](\w+)["']""")
_OWNER_LIMIT = {"owner_quota_short": "share_short", "total_limit": "share_total", "daily_limit": "share_daily"}


def share_kind(text: str | None) -> str | None:
    code = share_code(text)
    if code == "owner_limit":
        m = _SHARE_REASON.search(text or "")
        return _OWNER_LIMIT.get(m.group(1) if m else "", "share_owner_busy")
    if code == "owner_error" and (m := _SHARE_REASON.search(text or "")) and m.group(1) == "no_model":  # 分享方这台电脑没有能用的模型（forward.py NO_MODEL，502）
        return "share_owner_no_model"
    return None if code is None else SHARE_CODES.get(code, "share_error")


def wait_note(ahead: int | None, lang: str = "zh") -> str:
    """共享并发满、排队等的时候状态行上的一句话（agent.status.note）。"""
    m = WAIT_NOTES[ahead if ahead in (None, 0) else "n"]
    return (m.get(lang) or m["zh"]).format(n=ahead)


def message(kind: str, lang: str = "zh", host: str = "", foreign: bool = False, proxied: bool = False) -> str:
    key = kind
    if kind == "connect":
        key = "connect_proxied" if proxied else ("connect_foreign" if foreign else "connect")
    m = MESSAGES.get(key) or MESSAGES["unknown"]
    s = m.get(lang) or m["zh"]
    h = f"（{host}）" if host and lang != "en" else (f" ({host})" if host else "")
    return s.format(host=h)


_MODEL_DIAGNOSTIC = re.compile(
    r"[\r\n{}]|Traceback|\b\w+(?:Error|Exception)\b|Expecting value: line|\bHTTP\s+\d{3}\b|Incorrect API key provided|\bsk-[\w-]+|"
    r"(^|[\s（：:\x22\x27])(?:[A-Z]:[\\/]|/(?:[^/\s]+/)+)|token_file|finish_reason|max_tokens|keep_alive|"
    r"PAM_CONTEXT_TIER|first_token_timeout_s|config\.toml|familiar\.env|JSON Schema|资源租约|资源协调器|凭据文件|ambiguous_target", re.I)


def public_model_result(result: dict, lang: str) -> dict:
    """旧检查和恢复记录也可能来自旧版服务。保留结构化测量值，不转发诊断文本。"""
    out = dict(result)
    if "error_detail" in out:
        out["error_detail"] = None
    if out.get("id") in ("reply", "tools", "json_schema", "vision") and out.get("state") != "skipped" and "detail" in out:
        out["detail"] = ""
    for key in ("error", "detail"):
        text = out.get(key)
        if not isinstance(text, str) or not text:
            continue
        kind = out.get("error_kind") or out.get("reason_code")
        if (kind in ("verify_failed", "save_failed", "sync_failed", "install_start_failed")
                or _MODEL_DIAGNOSTIC.search(text) or (lang == "en" and re.search(r"[一-鿿]", text))):
            if key == "detail":
                out[key] = ""
            elif kind == "tools_unsupported":
                out[key] = "Choose a model that supports tool calls." if lang == "en" else "请换用支持工具调用的模型。"
            elif kind in MESSAGES and kind != "paid_fallback_needs_ok":
                out[key] = message(kind, lang)
            else:
                out[key] = message(classify(None, text), lang)
    for key in ("test", "recovery"):
        if isinstance(out.get(key), dict):
            out[key] = public_model_result(out[key], lang)
    if isinstance(out.get("checks"), list):
        out["checks"] = [public_model_result(c, lang) for c in out["checks"] if isinstance(c, dict)]
    return out


def explain(err: BaseException | str | None, lang: str = "zh") -> dict:
    """{kind, message, detail}：message 给用户看；detail 仅供内部诊断，不能作为 error_detail 返回。"""
    if err is None:
        return {"kind": "unknown", "message": message("unknown", lang), "detail": ""}
    detail = err if isinstance(err, str) else (f"{type(err).__name__}: {err}" if str(err) else type(err).__name__)
    kind = getattr(err, "kind", None) if not isinstance(err, str) else None
    if kind not in KINDS:
        kind = classify(getattr(err, "status", None), detail)
    host = getattr(err, "host", "") or ""
    if kind == "paid_fallback_needs_ok":
        src, primary = getattr(err, "paid_source", None) or {}, getattr(err, "primary", None) or {}
        reason = explain(getattr(err, "inner", None), lang)
        s = MESSAGES[kind].get(lang) or MESSAGES[kind]["zh"]
        msg = s.format(primary=primary.get("name", ""), source=src.get("name", ""), reason=reason["message"])
        return {"kind": kind, "message": msg, "detail": detail, "source": dict(src), "primary": dict(primary), "reason_kind": reason["kind"]}
    out = {"kind": kind, "message": message(kind, lang, host, getattr(err, "foreign", False), getattr(err, "proxied", False)), "detail": detail}
    srcs = getattr(err, "per_source", None) if not isinstance(err, str) else None
    unavailable = getattr(err, "unavailable_sources", None) if not isinstance(err, str) else None
    if srcs and len(srcs) > 1:
        # 几个来源都试过、都没成：逐个说各自为什么（不只讲最后一个）
        each = [(n, explain(e, lang)) for n, e in srcs]
        out["sources"] = [{"name": n, "kind": i["kind"], "message": i["message"]} for n, i in each]
        if lang == "en":
            out["message"] = "None of your model sources worked. " + " ".join(f"“{n}”: {i['message']}" for n, i in each)
        else:
            out["message"] = "试过的模型来源都没成功。" + "".join(f"「{n}」：{i['message']}" for n, i in each)
    if unavailable:
        out["unavailable_sources"] = [dict(u) for u in unavailable]
        out["actions"] = ["retry", "discover_local", "open_models"]
        if not (srcs and len(srcs) > 1):
            out["sources"] = [{"id": u.get("id"), "name": u.get("name") or u.get("id"), "kind": u.get("kind"),
                               "reason_code": u.get("reason_code"), "attempted": bool(u.get("attempted")),
                               "message": message(str(u.get("kind") or "unknown"), lang)} for u in unavailable]
            if getattr(err, "blocked", False) or not any(u.get("attempted") for u in unavailable):
                parts = []
                for u in out["sources"]:
                    if lang == "en":
                        status = "tried" if u["attempted"] else "not tried"
                        parts.append(f"“{u['name']}” ({status}): {u['message']}")
                    else:
                        noun = "已尝试" if u["attempted"] else "暂不可用（尚未重试）"
                        parts.append(f"「{u['name']}」{noun}：{u['message']}")
                out["message"] = ("当前没有可直接使用的模型来源。" if lang != "en" else "No model source is available right now. ") + " ".join(parts)
    return out
