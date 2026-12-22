#!/usr/bin/env bash
# 探测 heyi 上的 Strata（Qwen3.8-Flash）：端口、模型列表、关思考链的工具调用；并测本机隧道 18792。
# 用法：scripts/probe_heyi_model.sh   （需在终端面板运行：沙箱内 ssh 被拒）
MODEL="${MODEL:-qwen3.8-flash-next-gyro-gyro-s}"
echo "== local tunnel 18792"
curl -s -m 5 http://127.0.0.1:18792/v1/models | head -c 300; echo
echo "== heyi 127.0.0.1:18099"
ssh -o ConnectTimeout=40 "${HOST:-heyi-lan}" "MODEL=$MODEL bash -s" <<'EOF'
ss -ltnp | grep 18099
curl -s -m 5 http://127.0.0.1:18099/v1/models | head -c 400; echo
curl -s -m 90 -w "\nHTTP %{http_code} %{time_total}s\n" -H "content-type: application/json" http://127.0.0.1:18099/v1/chat/completions -d "{\"model\":\"$MODEL\",\"chat_template_kwargs\":{\"enable_thinking\":false},\"messages\":[{\"role\":\"user\",\"content\":\"call the noop tool once\"}],\"tools\":[{\"type\":\"function\",\"function\":{\"name\":\"noop\",\"description\":\"no-op\",\"parameters\":{\"type\":\"object\",\"properties\":{}}}}]}" | tail -c 600
EOF
