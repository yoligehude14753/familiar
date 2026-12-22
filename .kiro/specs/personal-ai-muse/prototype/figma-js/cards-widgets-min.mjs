// 干什么：拼好的 use_figma code 超过 50000 字符（use_figma 上限）时，包成 async 函数只删空白/注释（不 compress 不 mangle），原地改写 out/<名>.js
// 怎么跑：node cards-widgets-min.mjs out/cards-widgets.js（cards-widgets-run.sh 超限时自动调用）
// 需要：web 依赖里的 rolldown，用它公开的 rolldown/utils 入口（按本仓库 web/ 解析；WEB_DIR 可覆盖）
import fs from 'fs';
import path from 'path';
import { createRequire } from 'module';
import { fileURLToPath, pathToFileURL } from 'url';
const LIMIT = 50000;
const web = process.env.WEB_DIR || path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../../../web');
const f = process.argv[2];
const src = fs.readFileSync(f, 'utf8');
if (src.length <= LIMIT) process.exit(0);
const { minifySync } = await import(pathToFileURL(createRequire(path.join(web, 'package.json')).resolve('rolldown/utils')).href);
const r = minifySync('x.js', `globalThis.__pam=async()=>{\n${src}\n};`, { compress: false, mangle: false });
if (r.errors?.length) { console.error(JSON.stringify(r.errors).slice(0, 800)); process.exit(1); }
const code = `${r.code.trim()}\nreturn await globalThis.__pam();`;
if (code.length > LIMIT) { console.error(`still ${code.length} > ${LIMIT}`); process.exit(1); }
fs.writeFileSync(f, code);
console.log(`minified ${src.length} -> ${code.length}`);
