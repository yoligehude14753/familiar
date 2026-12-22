// 统一图标集（design/icons/svg，Lucide 1.64.0 ISC + custom）；由 figma-direct.py 按用到的概念注入，不要手改
const PI_SVG = {"ext":["M15 3h6v6","M10 14 21 3","M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"],"eye":["M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0","M9 12a3 3 0 1 0 6 0a3 3 0 1 0 -6 0Z"],"sparkle":["M11.017 2.814a1 1 0 0 1 1.966 0l1.051 5.558a2 2 0 0 0 1.594 1.594l5.558 1.051a1 1 0 0 1 0 1.966l-5.558 1.051a2 2 0 0 0-1.594 1.594l-1.051 5.558a1 1 0 0 1-1.966 0l-1.051-5.558a2 2 0 0 0-1.594-1.594l-5.558-1.051a1 1 0 0 1 0-1.966l5.558-1.051a2 2 0 0 0 1.594-1.594z","M20 2v4","M22 4h-4","M2 20a2 2 0 1 0 4 0a2 2 0 1 0 -4 0Z"],"palette":["M12 22a1 1 0 0 1 0-20 10 9 0 0 1 10 9 5 5 0 0 1-5 5h-2.25a1.75 1.75 0 0 0-1.4 2.8l.3.4a1.75 1.75 0 0 1-1.4 2.8z","M13 6.5a0.5 0.5 0 1 0 1 0a0.5 0.5 0 1 0 -1 0Z","M17 10.5a0.5 0.5 0 1 0 1 0a0.5 0.5 0 1 0 -1 0Z","M6 12.5a0.5 0.5 0 1 0 1 0a0.5 0.5 0 1 0 -1 0Z","M8 7.5a0.5 0.5 0 1 0 1 0a0.5 0.5 0 1 0 -1 0Z"]};
const PI_STROKE = 1.5;
// 只允许 16 / 20 / 24 三档（docs/design/icons.md 规则 3）；颜色可传 hex 或 [hex, alpha]；概念名带 -filled 是实心选中态
function PI(parent, k, size, col) {
  if (![16, 20, 24].includes(size)) throw new Error(`图标 ${k} 尺寸 ${size} 不在 16/20/24`);
  const d = PI_SVG[k]; if (!d) throw new Error(`图标 ${k} 不在统一图标集`);
  const [hex, a] = Array.isArray(col) ? col : [col, 1], solidFill = k.endsWith("-filled");
  const body = d.map(p => `<path d="${p}"/>`).join("");
  const n = figma.createNodeFromSvg(`<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="${solidFill ? hex : "none"}" fill-rule="evenodd" stroke="${hex}" stroke-width="${PI_STROKE}" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`);
  n.name = "图标/" + k; parent.appendChild(n); n.opacity = a; return n;
}
// 生成文件，勿手改：soul-avatar-gen.ts 按 web 几何 + defaults.json 出的静态关键帧 SVG（批 pages-b）
const SOUL_DICT = ["M18.00 62.16C18.00 44.18 33.75 32.00 50.00 32.00C66.25 32.00 82.00 44.18 82.00 62.16C82.00 71.26 72.70 84.00 50.00 84.00C27.30 84.00 18.00 71.26 18.00 62.16Z","M50.00 34.00L49.43 32.86L48.99 31.71L48.80 30.57L48.91 29.43L49.28 28.29L49.82 27.14L50.36 28.27L51.50 30.02L53.17 31.12L55.06 31.45L56.85 31.03L58.26 29.98L59.09 28.53L59.27 26.95L58.82 25.52L57.90 24.44L56.69 23.85L55.44 23.81","<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"100\" height=\"100\" viewBox=\"0 0 100 100\"><defs><linearGradient id=\"","\" gradientUnits=\"userSpaceOnUse\" x1=\"0\" y1=\"","\"/><stop offset=\"1\" stop-color=\"","<stop offset=\"0\" stop-color=\"","\"/></linearGradient></defs><circle cx=\"50\" cy=\"50\" r=\""," stroke-linecap=\"round\" stroke-linejoin=\"round\""," fill=\"none\" stroke=\"",") translate(","<g transform=\"translate(","<g transform=\"rotate(","<ellipse cx=\"","<circle cx=\"","\" fill=\"url(#","\" stroke-width=\"","\"/><g transform=\"","<polygon points=\""," scale(1 1","\" fill=\"","\" cy=\"","\" rx=\"","\" ry=\""];
const SOUL_UN = (v) => typeof v === "string" ? v.replace(/¤(\d+)¤/g, (_, i) => SOUL_DICT[+i]) : Array.isArray(v) ? v.map(SOUL_UN) : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, SOUL_UN(x)])) : v;
const SOUL = SOUL_UN({"ms":{"bounce":700,"dizzy":2400,"glance":500,"glint":600,"hearts":2000,"hop":700,"look_away":1600,"nod":700,"puff":900,"shake":800,"sigh":1800,"sparkle":1400,"startle":800,"tilt":1200,"wave":1500,"wink":900,"yawn":2000},"shape":{"blush_alpha":0.55,"blush_dx":15,"blush_rx":5.5,"blush_ry":3.2,"blush_y":68,"body_base_y":84,"body_bottom_flat":0.35,"body_cx":50,"body_h":52,"body_top_round":0.92,"body_w":64,"curl_len":16,"curl_turns":0.75,"curl_width":4.2,"disc_r":48,"eye_dx":11,"eye_hi_dx":-1.4,"eye_hi_dy":-2.2,"eye_hi_r":1.5,"eye_rx":4.6,"eye_ry":6.2,"eye_y":60,"mouth_stroke":2,"mouth_w":9,"mouth_y":70,"shadow_alpha_max":0.18,"shadow_alpha_min":0.1,"shadow_rx":22,"shadow_ry":3,"shadow_y":88},"palette":{"dark":{"blush":"#FF9FB6","body_bottom":"#A9BCF5","body_top":"#DCE5FF","curl":"#8FA8FF","disc":"#23262D","eye":"#1E2658","eye_hi":"#FFFFFF","fx":"#8FA8FF","mouth":"#1E2658","shadow":"#000000"},"light":{"blush":"#FF9FB6","body_bottom":"#C9D6FF","body_top":"#F4F7FF","curl":"#4C6FFF","disc":"#EEF2FB","eye":"#26306B","eye_hi":"#FFFFFF","fx":"#4C6FFF","mouth":"#26306B","shadow":"#0B1530"}},"bubble":{"bg_dark":"#2C2F36","bg_light":"#FFFFFF","center":[82,18],"debounce_ms":700,"font_ratio":0.62,"hold_default_ms":2400,"hold_max_ms":4000,"hold_min_ms":1200,"in_ms":220,"max_utf16":16,"min_avatar":24,"min_font":11,"min_px":16,"out_ms":160,"size_ratio":0.42,"swap_ms":120},"offline_alpha":0.6,"moodNames":["concerned","excited","happy","idle","listening","playful","proud","sad","sleepy","surprised","thinking","working"],"contract":["nod","wave","bounce","tilt","look_away","sparkle","type","sleep"],"ext":["hop","wink","startle","shake","sigh","yawn","puff","glance","hearts","dizzy","glint"],"model":{"light":"¤2¤g4tgg2¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g4tgg2)\"/>¤11¤-2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","dark":"¤2¤g2qqkj¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#DCE5FF¤4¤#A9BCF5¤6¤48¤19¤#23262D\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#000000\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g2qqkj)\"/>¤11¤-2.42 50 34)\"><path d=\"¤1¤\"¤8¤#8FA8FF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#1E2658\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#1E2658\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#1E2658¤15¤2\"¤7¤/></g></g></g><g fill=\"#8FA8FF\"></g></svg>","blink":"¤2¤g1n05w¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g1n05w)\"/>¤11¤-2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60) scale(1 0.08¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60) scale(1 0.08¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>"},"tiers":{"full":"¤2¤gz0q9x¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -5.63)\">¤11¤0 50 58)\">¤10¤50 84) scale(0.97 1.03)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gz0q9x)\"/>¤12¤35¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.34\"/>¤12¤65¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.34\"/>¤11¤4.83 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤68.63¤21¤7.36¤22¤7.75¤14¤gz0q9x)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤68.63¤21¤7.36¤22¤7.75¤14¤gz0q9x)\"/></g><path d=\"M45.50 70.00Q50.00 73.33 54.50 70.00Q50.00 76.37 45.50 70.00Z¤19¤#26306B\" stroke=\"#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"><g opacity=\"1\">¤17¤20,22 21.06,24.54 23.8,24.76 21.71,26.56 22.35,29.24 20,27.8 17.65,29.24 18.29,26.56 16.2,24.76 18.94,24.54\"/>¤17¤80,26.8 80.85,28.84 83.04,29.01 81.37,30.44 81.88,32.59 80,31.44 78.12,32.59 78.63,30.44 76.96,29.01 79.15,28.84\"/>¤17¤30,9.4 30.69,11.05 32.47,11.2 31.11,12.36 31.53,14.1 30,13.17 28.47,14.1 28.89,12.36 27.53,11.2 29.31,11.05\"/></g></g></svg>","lite":"¤2¤gekma1¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -3.38)\">¤11¤0 50 58)\">¤10¤50 84) scale(0.97 1.03)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gekma1)\"/>¤12¤35¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.34\"/>¤12¤65¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.34\"/>¤11¤2.9 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤68.63¤21¤7.36¤22¤7.75¤14¤gekma1)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤68.63¤21¤7.36¤22¤7.75¤14¤gekma1)\"/></g><path d=\"M45.50 70.00Q50.00 73.33 54.50 70.00Q50.00 76.37 45.50 70.00Z¤19¤#26306B\" stroke=\"#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"><g opacity=\"1\">¤17¤74,26.26 74.99,28.64 77.56,28.84 75.6,30.52 76.2,33.03 74,31.68 71.8,33.03 72.4,30.52 70.44,28.84 73.01,28.64\"/></g></g></svg>","static":"¤2¤g3gikw¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84) scale(0.97 1.03)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g3gikw)\"/>¤12¤35¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.34\"/>¤12¤65¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.34\"/>¤11¤0 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤68.63¤21¤7.36¤22¤7.75¤14¤g3gikw)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤68.63¤21¤7.36¤22¤7.75¤14¤g3gikw)\"/></g><path d=\"M45.50 70.00Q50.00 73.33 54.50 70.00Q50.00 76.37 45.50 70.00Z¤19¤#26306B\" stroke=\"#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\">¤17¤22,22.4 22.95,24.69 25.42,24.89 23.54,26.5 24.12,28.91 22,27.62 19.88,28.91 20.46,26.5 18.58,24.89 21.05,24.69\"/>¤17¤78,23 78.79,24.91 80.85,25.07 79.28,26.42 79.76,28.43 78,27.35 76.24,28.43 76.72,26.42 75.15,25.07 77.21,24.91\"/></g></svg>","compact":"¤2¤g8fd33¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -2.09)\">¤11¤1.61 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g8fd33)\"/>¤11¤6.44 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0.64 -0.66)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g><rect x=\"55.4\" y=\"50.8\" width=\"11.2\" height=\"3.9¤14¤g8fd33)\" transform=\"rotate(0 61 53.8)\"/></g><path d=\"M46.40 70.00Q50.00 70.00 53.60 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\">¤13¤30¤20¤22\" r=\"2.4\" opacity=\"1\"/></g></svg>"},"mount":{"idle":"¤2¤g0nno7¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g0nno7)\"/>¤11¤-2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","idle_dark":"¤2¤gnlkkd¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#DCE5FF¤4¤#A9BCF5¤6¤48¤19¤#23262D\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#000000\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gnlkkd)\"/>¤11¤-2.42 50 34)\"><path d=\"¤1¤\"¤8¤#8FA8FF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#1E2658\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#1E2658\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#1E2658¤15¤2\"¤7¤/></g></g></g><g fill=\"#8FA8FF\"></g></svg>","happy":"¤2¤gf9fc2¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -4.02)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gf9fc2)\"/>¤12¤35¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.19\"/>¤12¤65¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.19\"/>¤11¤3.62 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤70.82¤21¤7.36¤22¤7.75¤14¤gf9fc2)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤70.82¤21¤7.36¤22¤7.75¤14¤gf9fc2)\"/></g><path d=\"M45.50 70.00Q50.00 72.03 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","working":"¤2¤g2dgch¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -1.61)\">¤11¤2 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g2dgch)\"/>¤11¤3.22 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0.8 0.48)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g><rect x=\"33.4\" y=\"50.8\" width=\"11.2\" height=\"3.52¤14¤g2dgch)\" transform=\"rotate(-6 39 53.8)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g><rect x=\"55.4\" y=\"50.8\" width=\"11.2\" height=\"3.52¤14¤g2dgch)\" transform=\"rotate(6 61 53.8)\"/></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\">¤13¤50¤20¤94\" r=\"2.2\"/></g></svg>","offline":"¤2¤gu3fr8¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gu3fr8)\"/>¤11¤0 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","offline_dark":"¤2¤gp66ev¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#DCE5FF¤4¤#A9BCF5¤6¤48¤19¤#23262D\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#000000\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gp66ev)\"/>¤11¤0 50 34)\"><path d=\"¤1¤\"¤8¤#8FA8FF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#1E2658\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#1E2658\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#1E2658¤15¤2\"¤7¤/></g></g></g><g fill=\"#8FA8FF\"></g></svg>"}});
// 干什么：soul-avatar use_figma 共用辅助：在已有页面里按名字取 / 建 "soul-avatar/" 开头的顶层 frame（幂等，只清自己的子节点）、放 SVG 形象、写字（套 text styles type-*）
// 怎么跑：由 soul-avatar-run.sh 拼在 out/soul-avatar-geom-<批>.js 之后、各批脚本之前，整段作为 use_figma code 执行
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag 的 `0 令牌与组件`（设计稿）、`1 macOS`（桌面挂载）、`2 Android`（手机挂载）三页；不碰别的节点
const PFX = "soul-avatar/";
const PG = {};
for (const k of ["0", "1", "2"]) { PG[k] = figma.root.children.find(p => p.name.startsWith(k + " ")); await PG[k].loadAsync(); }
// 区域原点：本页 "soul-avatar/标题" 的位置；还没有就建在本页其他内容下方 240（各批共用同一原点）
const ORG = {};
async function origin(k) {
  if (ORG[k]) return ORG[k];
  const pg = PG[k];
  let t = pg.children.find(n => n.name === PFX + "标题");
  if (!t) {
    const rest = pg.children.filter(n => !n.name.startsWith(PFX));
    t = figma.createText(); pg.appendChild(t); t.name = PFX + "标题";
    await figma.loadFontAsync({ family: FAM, style: "Bold" }); t.fontName = { family: FAM, style: "Bold" }; t.fontSize = 40; t.fills = [solid(INK)];
    t.characters = "soul 形象与动作（规格 specs/agent-soul-avatar.md；F29）";
    t.x = Math.min(0, ...rest.map(n => n.x)); t.y = Math.max(0, ...rest.map(n => n.y + n.height)) + 240;
  }
  return (ORG[k] = { x: t.x, y: t.y + 120 });
}
const av = await figma.listAvailableFontsAsync();
const FAM = av.some(f => f.fontName.family === "Noto Sans SC") ? "Noto Sans SC" : "Inter";
async function font(style) {
  const f = av.find(x => x.fontName.family === FAM && x.fontName.style === style) || av.find(x => x.fontName.family === FAM);
  await figma.loadFontAsync(f.fontName);
  return f.fontName;
}
const R = await font("Regular"), MD = await font("Medium"), BD = await font("Bold");
const rgb = h => { const n = parseInt(h.slice(1), 16); return { r: ((n >> 16) & 255) / 255, g: ((n >> 8) & 255) / 255, b: (n & 255) / 255 }; };
const solid = (h, o = 1) => ({ type: "SOLID", color: rgb(h), opacity: o });
const INK = "#111112", GREY = "#6B6E73", LINE = "#E3E5EA", BG = "#FFFFFF", DARK = "#16181D";
const shots = [];
// 结果里逐帧列名字、子节点数、文字数，便于核对 bubble / tiers / tap 等有没有画全
const shotList = () => shots.map(f => ({ id: f.id, name: f.name, children: f.children.length, texts: f.findAll(n => n.type === "TEXT").length }));

// text styles：按字号选最近的 type-*，同步写入它的字体、字号、行高，最后 styled() 统一挂上样式（异步）
const STY = {}; for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); STY[s.name] = s; }
const pend = [];
function pickStyle(size, fnt) { return size >= 20 ? "type-page-title" : size >= 15 ? "type-card-title" : size >= 13 ? (fnt === R ? "type-body" : "type-section") : fnt === R ? "type-caption" : "type-section"; }
async function styled() { for (const [t, s] of pend) { const c = t.fills; await t.setTextStyleIdAsync(s.id); t.fills = c; } pend.length = 0; }
// 顶层 frame：页 k 上按名字（加前缀）找，没有就建；有就清空子节点（幂等）。x / y 相对本页区域原点。返回 frame
async function top(name, x, y, w, h, fill = BG, k = "0") {
  const pg = PG[k], o = await origin(k);
  let f = pg.children.find(n => n.type === "FRAME" && n.name === PFX + name);
  if (!f) { f = figma.createFrame(); f.name = PFX + name; pg.appendChild(f); }
  for (const c of [...f.children]) c.remove();
  f.x = o.x + x; f.y = o.y + y; f.resize(w, h); f.fills = [solid(fill)]; f.clipsContent = true;
  shots.push(f);
  return f;
}
// 文字（绝对定位）
function T(parent, s, x, y, size = 13, color = INK, fnt = R, o = {}) {
  const t = figma.createText();
  const st = o.raw ? null : STY[pickStyle(size, fnt)];
  if (st) { t.fontName = st.fontName; t.fontSize = st.fontSize; t.lineHeight = st.lineHeight; pend.push([t, st]); }
  else { t.fontName = fnt; t.fontSize = size; t.lineHeight = { unit: "PERCENT", value: o.lh ?? 140 }; }
  t.characters = s; t.fills = [solid(color)];
  t.textAlignHorizontal = o.align ?? "LEFT";
  parent.appendChild(t);
  if (o.w) { t.textAutoResize = "HEIGHT"; t.resize(o.w, t.height); } else t.textAutoResize = "WIDTH_AND_HEIGHT";
  t.x = x; t.y = y;
  return t;
}
// 形象：SVG（viewBox 100）缩放到 size，命名便于检索
function A(parent, svg, x, y, size, name, opacity = 1) {
  const n = figma.createNodeFromSvg(svg);
  n.name = name; n.rescale(size / 100); n.x = x; n.y = y; n.opacity = opacity;
  parent.appendChild(n);
  return n;
}
// 一格：形象 + 下方说明（居左）
function cell(parent, svg, x, y, size, label, sub) {
  A(parent, svg, x, y, size, label);
  T(parent, label, x, y + size + 8, 12, INK, MD);
  if (sub) T(parent, sub, x, y + size + 26, 11, GREY, R, { w: Math.max(size, 120) });
}
function rect(parent, x, y, w, h, fill, r = 0, name = "底") {
  const n = figma.createRectangle(); n.name = name; n.x = x; n.y = y; n.resize(w, h); n.fills = [solid(fill)]; n.cornerRadius = r; parent.appendChild(n); return n;
}
// emoji 气泡（和产品同参数：直径 = max(min_px, size × size_ratio)，中心在 center%，左下尖角）
function bubble(parent, x0, y0, size, emoji, opacity = 1, scale = 1, dark = false) {
  const B = SOUL.bubble, d = Math.max(B.min_px, size * B.size_ratio) * scale;
  const cx = x0 + size * B.center[0] / 100, cy = y0 + size * B.center[1] / 100;
  const g = [];
  const tip = figma.createRectangle(); tip.resize(d * 0.28, d * 0.28); tip.cornerRadius = 2; tip.rotation = 45;
  tip.x = cx - d / 2 + d * 0.12; tip.y = cy + d / 2 - d * 0.18; tip.fills = [solid(dark ? B.bg_dark : B.bg_light)]; tip.opacity = opacity; parent.appendChild(tip); g.push(tip);
  const c = figma.createEllipse(); c.name = "气泡"; c.resize(d, d); c.x = cx - d / 2; c.y = cy - d / 2; c.fills = [solid(dark ? B.bg_dark : B.bg_light)];
  c.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.18 }, offset: { x: 0, y: 2 }, radius: 6, spread: 0, visible: true, blendMode: "NORMAL" }];
  c.opacity = opacity; parent.appendChild(c); g.push(c);
  const fs = Math.max(B.min_font, d * B.font_ratio);
  const t = T(parent, emoji, 0, 0, fs, INK, R, { lh: 100, raw: true }); t.x = cx - t.width / 2; t.y = cy - t.height / 2; t.opacity = opacity; g.push(t);
  return g;
}
const MOOD_ZH = { idle: "平静", listening: "倾听", thinking: "思考", working: "工作", happy: "开心", excited: "兴奋", surprised: "惊讶", concerned: "担心", sad: "难过", sleepy: "困", proud: "得意", playful: "调皮" };
const ACT_ZH = { nod: "点头", wave: "挥动", bounce: "弹跳", tilt: "歪头", look_away: "看向别处", sparkle: "冒星星", type: "打字（循环）", sleep: "睡觉（循环）", hop: "小跳", wink: "眨单眼", startle: "吓一跳", shake: "摇晃", sigh: "叹气", yawn: "哈欠", puff: "挺胸", glance: "看一眼", hearts: "冒爱心", dizzy: "晕", glint: "闪一下" };
// 干什么：画 avatar/bubble（五个尺寸下 emoji 气泡位置、进出关键帧、和名字胶囊避让）、avatar/tiers（full / lite / static / compact）；顶部栏挂载与连接状态在 2 Android、1 macOS 各一套（中英）
// 怎么跑：sh soul-avatar-run.sh soul-avatar-pages-b@pages-b
// 需要：out/soul-avatar-geom-pages-b.js（soul-avatar-gen.ts 生成）
const SIZES = [24, 28, 40, 56, 100];
function pill(parent, name, cx, y, dark = false, status) {
  const t = T(parent, name, 0, 0, 15, dark ? "#F2F3F5" : INK, MD);
  const u = status ? T(parent, status, 0, 0, 12, dark ? "#A6ABB5" : GREY, R) : null;
  const w = Math.max(t.width, u ? u.width : 0) + 24, h = u ? 44 : 28;
  const r = rect(parent, cx - w / 2, y, w, h, dark ? "#2C2F36" : "#FFFFFF", h / 2, "名字胶囊");
  r.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.08 }, offset: { x: 0, y: 1 }, radius: 4, spread: 0, visible: true, blendMode: "NORMAL" }];
  for (const n of u ? [t, u] : [t]) { parent.appendChild(n); n.x = cx - n.width / 2; }
  t.y = y + 4; if (u) u.y = y + 24;
}
// ---- avatar/bubble
{
  const f = await top("avatar/bubble", 1700, 620, 1500, 760);
  T(f, "avatar/bubble · emoji 气泡", 40, 32, 20, INK, BD);
  T(f, `圆形气泡叠在形象右上（中心 ${SOUL.bubble.center[0]}% / ${SOUL.bubble.center[1]}%），可越出形象；直径 = max(${SOUL.bubble.min_px}, 尺寸 × ${SOUL.bubble.size_ratio})；形象小于 ${SOUL.bubble.min_avatar} 不出气泡。补推、过期事件、离线时不出。`, 40, 66, 13, GREY, R, { w: 1400 });
  let x = 60;
  SIZES.forEach(s => { A(f, SOUL.model.light, x, 230 - s / 2, s, `${s}px`); if (s >= SOUL.bubble.min_avatar) bubble(f, x, 230 - s / 2, s, "👍"); T(f, `${s}`, x, 300, 12, INK, MD); x += s + 120; });
  T(f, "进出关键帧（56 px）", 40, 360, 15, INK, BD);
  const K = [["进 0 ms", 0.0, 0.6], [`进 ${SOUL.bubble.in_ms} ms`, 1, 1], ["停留", 1, 1], [`换 emoji 交叉淡入 ${SOUL.bubble.swap_ms} ms`, 1, 1], [`出 ${SOUL.bubble.out_ms} ms`, 0.3, 0.8]];
  K.forEach(([l, op, sc], i) => { const x0 = 60 + i * 270; A(f, SOUL.model.light, x0, 420, 56, l); bubble(f, x0, 420, 56, i === 3 ? "🎉" : "👍", op || 0.05, sc); T(f, l, x0, 500, 12, INK, MD); });
  T(f, "停留时长 = ttl 夹到 1.2–4 s（没有 ttl 时 2.4 s）；进场先去抖 0.7 s。", 60, 526, 12, GREY);
  T(f, "和名字胶囊避让：胶囊压在头像下沿居中，气泡在右上，两者不重叠（72 dp / 56 px 实测位置）", 40, 580, 15, INK, BD);
  [[72, 60, "Android 72 dp"], [56, 420, "web 56 px"]].forEach(([s, x0, l]) => { A(f, SOUL.model.light, x0, 620, s, l); bubble(f, x0, 620, s, "❤️"); pill(f, "Puse", x0 + s / 2, 620 + s - 10); T(f, l, x0 + s + 60, 640, 12, GREY); });
}
// ---- avatar/tiers
{
  const f = await top("avatar/tiers", 1700, 1440, 1500, 420);
  T(f, "avatar/tiers · 降级档", 40, 32, 20, INK, BD);
  const items = [["full", "full · 30 fps", "全部循环、旁挂和粒子"], ["lite", "lite · 20 fps，幅度 ×0.6", "低端设备；兴奋的星星换成一颗闪光"], ["static", "static · 不跑帧", "省电、减弱动态效果；只留表情和静态标记，动作改成短暂停住的姿态"], ["compact", "compact · 小于 40", "不画旁挂粒子（三点只留一点）；点击的爱心、星星保留"]];
  items.forEach(([k, a, b], i) => cell(f, SOUL.tiers[k], 40 + i * 360, 100, 140, a, b));
  T(f, "web：设备内存 ≤ 2 GB 或 ≤ 2 核 → lite；Android：内存 < 3 GB 或帧间隔 p90 > 34 ms 连续两个窗口 → 降一档；省电、低内存、关动画 → static。阈值未在真机量过。", 40, 340, 12, GREY, R, { w: 1400 });
}
// ---- avatar/mount：手机（2 Android）、桌面（1 macOS）各一套，中英文各一张；每行一个连接 / 活动状态
{
  const L = {
    zh: { t: "顶部栏形象 · 各状态", d: "形象只在顶部栏是活的；其他位置只画静态姿态。点形象先播反应，再交给顶部栏。", work: "努力工作中",
      rows: [["已连接 · 空闲", "开心循环；有 emoji 时气泡叠在右上"], ["回复进行中", "工作中：眼看右下，小点绕身体；胶囊第二行写活动状态"], ["连接中 / 重连中", "照常眨眼和扫视，不变淡；不播动作和气泡"], ["连不上", `停成静帧，不透明度 ${SOUL.offline_alpha}；点击不播反应`]], dark: "深色" },
    en: { t: "Top bar avatar · States", d: "The avatar is only live in the top bar; everywhere else it shows a still pose. Tapping plays a reaction, then hands off to the top bar.", work: "Working hard",
      rows: [["Connected · Idle", "Happy loop; an emoji bubble sits at the top right"], ["Replying", "Working: eyes look down-right, a dot circles the body; the pill's second line shows the activity"], ["Connecting / Reconnecting", "Keeps blinking and glancing, no fade; no actions or bubbles"], ["Can't connect", `Freezes on a still frame at ${SOUL.offline_alpha} opacity; taps don't react`]], dark: "Dark" },
  };
  const states = [[SOUL.mount.happy, 1, "❤️", 0], [SOUL.mount.working, 1, null, 1], [SOUL.mount.idle, 1, null, 0], [SOUL.mount.offline, SOUL.offline_alpha, null, 0]];
  const hamb = (f, x, y, dark) => { const b = figma.createEllipse(); b.name = "菜单按钮"; b.resize(40, 40); b.x = x; b.y = y; b.fills = [solid(dark ? "#2C2F36" : "#FFFFFF")]; b.strokes = [solid("#000000", 0.08)]; f.appendChild(b); [0, 1, 2].forEach(i => rect(f, x + 12, y + 14 + i * 5, 16, 1.6, dark ? "#E8EAF0" : INK, 1, "菜单线")); };
  const dots = (f, x, y, dark) => [0, 1, 2].forEach(i => { const d = figma.createEllipse(); d.name = "更多"; d.resize(4, 4); d.x = x + i * 7; d.y = y; d.fills = [solid(dark ? "#E8EAF0" : INK)]; f.appendChild(d); });
  const plat = [
    { k: "2", and: true, W: 412, s: 72, barH: 120, name: "Android", x0: 0 },
    { k: "1", and: false, W: 1440, s: 56, barH: 104, name: "桌面", x0: 0 },
  ];
  for (const P of plat) {
    let y0 = 0;
    for (const lang of ["zh", "en"]) {
      const t = L[lang], rows = P.and ? [...states.map((s, i) => [s, i, false])] : [...states.map((s, i) => [s, i, false]), [[SOUL.mount.idle_dark, 1, null, 0], 0, true]];
      const side = P.and ? 0 : 260, cw = P.W - side, rowH = P.barH + (P.and ? 96 : 64);
      const f = await top(`${P.name} · ${lang === "zh" ? "中文" : "English"} · 顶部栏形象`, P.x0, y0, P.W, 120 + rows.length * rowH, "#F6F7FA", P.k);
      T(f, t.t, 24, 24, 20, INK, BD); T(f, t.d, 24, 58, 12, GREY, R, { w: P.W - 48 });
      rows.forEach(([[svg, op, emo, busy], i, dark], r) => {
        const y = 120 + r * rowH, bg = dark ? DARK : "#FFFFFF";
        if (side) { rect(f, 0, y, side, P.barH, dark ? "#1E2026" : "#F0F1F4", 0, "侧栏"); }
        rect(f, side, y, cw, P.barH, bg, 0, "顶部栏").strokes = [solid(dark ? "#2C2F36" : LINE)];
        hamb(f, side + 16, y + 8, dark); dots(f, side + cw - 40, y + 26, dark);
        const cx = side + cw / 2;
        A(f, svg, cx - P.s / 2, y + 4, P.s, `形象 ${P.s}`, op);
        if (emo) bubble(f, cx - P.s / 2, y + 4, P.s, emo, 1, 1, dark);
        pill(f, "Puse", cx, y + 4 + P.s - 10, dark, busy ? t.work : undefined);
        const lab = dark ? `${t.dark} · ${t.rows[0][0]}` : t.rows[i][0];
        T(f, lab, 24, y + P.barH + 12, 13, INK, MD); T(f, t.rows[i][1], 24, y + P.barH + 32, 12, GREY, R, { w: P.W - 48 });
      });
      y0 += 120 + rows.length * rowH + 120;
    }
  }
  // 旧版放在设计稿页的 avatar/mount 已拆成上面两套，删掉
  for (const n of PG["0"].children.filter(n => n.name === PFX + "avatar/mount" || n.name === "avatar/mount")) n.remove();
}
await styled();
return { ok: true, shots: shotList() };
