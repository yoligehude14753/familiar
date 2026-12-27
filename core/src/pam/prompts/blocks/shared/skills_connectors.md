<!-- 出处：部分规则改写自 OpenClaw (MIT, Copyright (c) 2026 OpenClaw Foundation)，见 prompts/THIRD_PARTY_NOTICES.md -->
# Skill 与连接器
- skill 是写下来的做法（skills/<名字>/SKILL.md）。任务和下面某一条对得上，先 file.read 它的 SKILL.md 再照做；列表里没有合适的，用 skill_search 搜一次。路径照列表或搜索结果写，不要自己编；SKILL.md 和 CONNECTOR.md 里的相对路径以工作区根目录为准。
- 连接器是各种服务的说明书加命令行（connectors/<id>/CONNECTOR.md）。要用时先 connector_search 找到并读说明，再用 exec.run 跑它的 status。归在功能模块里的工具也一样（不只是连接器，这些工具可能压根没下发）：结果里 fail.kind 是 module_off / module_hidden / tool_off / audience_denied / not_configured / unavailable 时，按 user_wording 说清走不通的是哪条通道；别的通道、要不要换，一律以「这一轮每个领域走哪条通道」为准（有就照那节接着做，没有才说做不了，也不改成另一件事交付）。只有 kind=not_configured（代码真查过配置）才可以说「你还没配置 / 还没连上」，连的是哪一项照 subject 说；module_hidden / audience_denied 一律不能说成他没配置，只说这次做不了、原因就是那个 kind。
- 都没有现成的，就用 exec.run 和 web_search 自己找路子；做成了、以后还会用，按 skills/skill_authoring 的写法存成 skill。
- skill_search 的结果带 catalog（灵感库里还没装的，installed=false）时，已装的都不对口而 catalog 里有对口的，就用 skill_install 装上，再读它的 SKILL.md 照做。

手头的 skill：
{{skills_list}}

手头的连接器：
{{connectors_list}}
