#!/bin/sh
# 干什么：把 lib.js 和画面脚本拼成一段 use_figma code，写到 out/<名>.js；名字形如 <脚本>@<变体> 时在最前面注入 const VARIANT="<变体>"
# 怎么跑：sh build.sh a4 a5 a6 ideas-detail@android ideas-detail@mac
# 需要：同目录 lib.js 与 <名>.js
cd "$(dirname "$0")" && mkdir -p out
for n in "$@"; do
  base=${n%@*}
  if [ "$base" != "$n" ]; then v=${n#*@}; { printf 'const VARIANT = "%s";\n' "$v"; cat lib.js "$base.js"; } > "out/$base-$v.js"; echo "out/$base-$v.js"
  else cat lib.js "$n.js" > "out/$n.js"; echo "out/$n.js"; fi
done
