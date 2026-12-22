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
// 生成文件，勿手改：soul-avatar-gen.ts 按 web 几何 + defaults.json 出的静态关键帧 SVG（批 pages-a）
const SOUL_DICT = ["M18.00 62.16C18.00 44.18 33.75 32.00 50.00 32.00C66.25 32.00 82.00 44.18 82.00 62.16C82.00 71.26 72.70 84.00 50.00 84.00C27.30 84.00 18.00 71.26 18.00 62.16Z","M50.00 34.00L49.43 32.86L48.99 31.71L48.80 30.57L48.91 29.43L49.28 28.29L49.82 27.14L50.36 28.27L51.50 30.02L53.17 31.12L55.06 31.45L56.85 31.03L58.26 29.98L59.09 28.53L59.27 26.95L58.82 25.52L57.90 24.44L56.69 23.85L55.44 23.81","<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"100\" height=\"100\" viewBox=\"0 0 100 100\"><defs><linearGradient id=\"","\" gradientUnits=\"userSpaceOnUse\" x1=\"0\" y1=\"","\"/><stop offset=\"1\" stop-color=\"","<stop offset=\"0\" stop-color=\"","\"/></linearGradient></defs><circle cx=\"50\" cy=\"50\" r=\""," stroke-linecap=\"round\" stroke-linejoin=\"round\""," fill=\"none\" stroke=\"",") translate(","<g transform=\"translate(","<g transform=\"rotate(","<ellipse cx=\"","<circle cx=\"","\" fill=\"url(#","\" stroke-width=\"","\"/><g transform=\"","<polygon points=\""," scale(1 1","\" fill=\"","\" cy=\"","\" rx=\"","\" ry=\""];
const SOUL_UN = (v) => typeof v === "string" ? v.replace(/¤(\d+)¤/g, (_, i) => SOUL_DICT[+i]) : Array.isArray(v) ? v.map(SOUL_UN) : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, SOUL_UN(x)])) : v;
const SOUL = SOUL_UN({"ms":{"bounce":700,"dizzy":2400,"glance":500,"glint":600,"hearts":2000,"hop":700,"look_away":1600,"nod":700,"puff":900,"shake":800,"sigh":1800,"sparkle":1400,"startle":800,"tilt":1200,"wave":1500,"wink":900,"yawn":2000},"shape":{"blush_alpha":0.55,"blush_dx":15,"blush_rx":5.5,"blush_ry":3.2,"blush_y":68,"body_base_y":84,"body_bottom_flat":0.35,"body_cx":50,"body_h":52,"body_top_round":0.92,"body_w":64,"curl_len":16,"curl_turns":0.75,"curl_width":4.2,"disc_r":48,"eye_dx":11,"eye_hi_dx":-1.4,"eye_hi_dy":-2.2,"eye_hi_r":1.5,"eye_rx":4.6,"eye_ry":6.2,"eye_y":60,"mouth_stroke":2,"mouth_w":9,"mouth_y":70,"shadow_alpha_max":0.18,"shadow_alpha_min":0.1,"shadow_rx":22,"shadow_ry":3,"shadow_y":88},"palette":{"dark":{"blush":"#FF9FB6","body_bottom":"#A9BCF5","body_top":"#DCE5FF","curl":"#8FA8FF","disc":"#23262D","eye":"#1E2658","eye_hi":"#FFFFFF","fx":"#8FA8FF","mouth":"#1E2658","shadow":"#000000"},"light":{"blush":"#FF9FB6","body_bottom":"#C9D6FF","body_top":"#F4F7FF","curl":"#4C6FFF","disc":"#EEF2FB","eye":"#26306B","eye_hi":"#FFFFFF","fx":"#4C6FFF","mouth":"#26306B","shadow":"#0B1530"}},"bubble":{"bg_dark":"#2C2F36","bg_light":"#FFFFFF","center":[82,18],"debounce_ms":700,"font_ratio":0.62,"hold_default_ms":2400,"hold_max_ms":4000,"hold_min_ms":1200,"in_ms":220,"max_utf16":16,"min_avatar":24,"min_font":11,"min_px":16,"out_ms":160,"size_ratio":0.42,"swap_ms":120},"offline_alpha":0.6,"moodNames":["concerned","excited","happy","idle","listening","playful","proud","sad","sleepy","surprised","thinking","working"],"contract":["nod","wave","bounce","tilt","look_away","sparkle","type","sleep"],"ext":["hop","wink","startle","shake","sigh","yawn","puff","glance","hearts","dizzy","glint"],"model":{"light":"¤2¤g4tgg2¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g4tgg2)\"/>¤11¤-2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","dark":"¤2¤g2qqkj¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#DCE5FF¤4¤#A9BCF5¤6¤48¤19¤#23262D\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#000000\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g2qqkj)\"/>¤11¤-2.42 50 34)\"><path d=\"¤1¤\"¤8¤#8FA8FF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#1E2658\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#1E2658\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#1E2658¤15¤2\"¤7¤/></g></g></g><g fill=\"#8FA8FF\"></g></svg>","blink":"¤2¤g1n05w¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g1n05w)\"/>¤11¤-2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60) scale(1 0.08¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60) scale(1 0.08¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>"},"tap":{"hop":"¤2¤ggkao3¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -3.22)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤¤9¤0 -6) scale(.97 1.04¤9¤-50 -84)\"><path d=\"¤0¤¤14¤ggkao3)\"/>¤11¤2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤70.88¤21¤7.36¤22¤7.75¤14¤ggkao3)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤70.88¤21¤7.36¤22¤7.75¤14¤ggkao3)\"/></g><path d=\"M45.50 70.00Q50.00 72.10 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","wink":"¤2¤gxg6l3¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -3.22)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gxg6l3)\"/>¤11¤2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60) scale(1 0.08¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","wave":"¤2¤gs2g8h¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -3.22)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤) rotate(-6¤9¤-50 -84)\"><path d=\"¤0¤¤14¤gs2g8h)\"/>¤11¤-15.59 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤70.17¤21¤7.36¤22¤7.75¤14¤gs2g8h)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤70.17¤21¤7.36¤22¤7.75¤14¤gs2g8h)\"/></g><path d=\"M45.50 70.00Q50.00 72.52 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","hearts":"¤2¤gs5p1i¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -4.02)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gs5p1i)\"/>¤12¤35¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.44\"/>¤12¤65¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.44\"/>¤11¤3.62 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤67.32¤21¤7.36¤22¤7.75¤14¤gs5p1i)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤67.32¤21¤7.36¤22¤7.75¤14¤gs5p1i)\"/></g><path d=\"M45.50 70.00Q50.00 73.36 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"><g fill=\"#FF6F91\" opacity=\"1\"><path transform=\"translate(-6 -9.2¤9¤50 33) scale(0.86¤9¤-50 -33)\" d=\"M50 30c-2-3-6-3-6 0.5c0 2.5 3 4.5 6 6.5c3-2 6-4 6-6.5c0-3.5-4-3.5-6-0.5z\"/><path transform=\"translate(0 -9.2¤9¤50 33) scale(0.86¤9¤-50 -33)\" d=\"M50 30c-2-3-6-3-6 0.5c0 2.5 3 4.5 6 6.5c3-2 6-4 6-6.5c0-3.5-4-3.5-6-0.5z\"/><path transform=\"translate(6 -9.2¤9¤50 33) scale(0.86¤9¤-50 -33)\" d=\"M50 30c-2-3-6-3-6 0.5c0 2.5 3 4.5 6 6.5c3-2 6-4 6-6.5c0-3.5-4-3.5-6-0.5z\"/></g></g></svg>","dizzy":"¤2¤ghlpqe¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -3.22)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤) rotate(3¤9¤-50 -84)\"><path d=\"¤0¤¤14¤ghlpqe)\"/>¤11¤2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60) scale(1 0.5¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60) scale(1 0.5¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 69.04Q50.00 70.00 54.50 70.96\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\">¤11¤60 50 24)\">¤17¤40,21 40.79,22.91 42.85,23.07 41.28,24.42 41.76,26.43 40,25.35 38.24,26.43 38.72,24.42 37.15,23.07 39.21,22.91\"/>¤17¤60,21 60.79,22.91 62.85,23.07 61.28,24.42 61.76,26.43 60,25.35 58.24,26.43 58.72,24.42 57.15,23.07 59.21,22.91\"/></g></g></svg>","busy":"¤2¤g7i4hq¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -1.61)\">¤11¤2 50 58)\">¤10¤50 84)¤18¤) scale(1.02 .97¤9¤-50 -84)\"><path d=\"¤0¤¤14¤g7i4hq)\"/>¤11¤3.22 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0.18)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g><rect x=\"33.4\" y=\"50.8\" width=\"11.2\" height=\"3.52¤14¤g7i4hq)\" transform=\"rotate(-6 39 53.8)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g><rect x=\"55.4\" y=\"50.8\" width=\"11.2\" height=\"3.52¤14¤g7i4hq)\" transform=\"rotate(6 61 53.8)\"/></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\">¤13¤50¤20¤94\" r=\"2.2\"/></g></svg>","calm":"¤2¤gxfid4¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -1.61)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤¤9¤0 1.5) scale(1 .96¤9¤-50 -84)\"><path d=\"¤0¤¤14¤gxfid4)\"/>¤11¤22 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0.54)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤70.88¤21¤7.36¤22¤7.75¤14¤gxfid4)\"/><rect x=\"33.4\" y=\"50.8\" width=\"11.2\" height=\"4.79¤14¤gxfid4)\" transform=\"rotate(12 39 53.8)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤70.88¤21¤7.36¤22¤7.75¤14¤gxfid4)\"/><rect x=\"55.4\" y=\"50.8\" width=\"11.2\" height=\"4.79¤14¤gxfid4)\" transform=\"rotate(-12 61 53.8)\"/></g><path d=\"M45.50 70.00Q50.00 69.26 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","sleepy":"¤2¤ge3hr5¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -1.29)\">¤11¤2.01 50 58)\">¤10¤50 84)¤18¤¤9¤0 -2)¤18¤.05¤9¤-50 -84)\"><path d=\"¤0¤¤14¤ge3hr5)\"/>¤11¤19.25 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60) scale(1 0.07¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤5.61¤22¤7.56¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60) scale(1 0.07¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤5.61¤22¤7.56¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g>¤12¤50¤20¤70.5¤21¤2.92¤22¤3.48¤19¤#26306B\"/></g></g></g><g fill=\"#4C6FFF\"><g stroke=\"#4C6FFF\" opacity=\"0.55\"><path d=\"M68 22h6l-6 6h6¤19¤none¤15¤1.8\"¤7¤/><path d=\"M77 13h4l-4 4h4¤19¤none¤15¤1.4\"¤7¤/></g></g></svg>"},"moods":{"idle":{"start":"¤2¤gxfv7i¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gxfv7i)\"/>¤11¤-2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","mid":"¤2¤gffikr¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -3.22)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gffikr)\"/>¤11¤2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","peak":"¤2¤g4f74t¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -3.22)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g4f74t)\"/>¤11¤2.42 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","static":"¤2¤g65uok¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g65uok)\"/>¤11¤0 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g></g><path d=\"M45.50 70.00Q50.00 70.55 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>"},"happy":{"start":"¤2¤goign2¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤goign2)\"/>¤12¤35¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.19\"/>¤12¤65¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.19\"/>¤11¤-3.62 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤70.82¤21¤7.36¤22¤7.75¤14¤goign2)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤70.82¤21¤7.36¤22¤7.75¤14¤goign2)\"/></g><path d=\"M45.50 70.00Q50.00 72.03 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","mid":"¤2¤gym6h6¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -4.02)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤gym6h6)\"/>¤12¤35¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.19\"/>¤12¤65¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.19\"/>¤11¤3.62 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤70.82¤21¤7.36¤22¤7.75¤14¤gym6h6)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤70.82¤21¤7.36¤22¤7.75¤14¤gym6h6)\"/></g><path d=\"M45.50 70.00Q50.00 72.03 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","peak":"¤2¤g9v3mo¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤19.36¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 -4.02)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤g9v3mo)\"/>¤12¤35¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.19\"/>¤12¤65¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.19\"/>¤11¤3.62 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤70.82¤21¤7.36¤22¤7.75¤14¤g9v3mo)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤70.82¤21¤7.36¤22¤7.75¤14¤g9v3mo)\"/></g><path d=\"M45.50 70.00Q50.00 72.03 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>","static":"¤2¤ga19to¤3¤32\" x2=\"0\" y2=\"84\">¤5¤#F4F7FF¤4¤#C9D6FF¤6¤48¤19¤#EEF2FB\"/>¤12¤50¤20¤88¤21¤22¤22¤3¤19¤#0B1530\" opacity=\"0.15\"/>¤10¤0 0)\">¤11¤0 50 58)\">¤10¤50 84)¤18¤)  translate(-50 -84)\"><path d=\"¤0¤¤14¤ga19to)\"/>¤12¤35¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.19\"/>¤12¤65¤20¤68¤21¤5.5¤22¤3.2¤19¤#FF9FB6\" opacity=\"0.19\"/>¤11¤0 50 34)\"><path d=\"¤1¤\"¤8¤#4C6FFF¤15¤4.2\"¤7¤/></g>¤10¤0 0)\">¤10¤39 60)¤18¤¤9¤-39 -60)\">¤12¤39¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤37.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤39¤20¤70.82¤21¤7.36¤22¤7.75¤14¤ga19to)\"/>¤10¤61 60)¤18¤¤9¤-61 -60)\">¤12¤61¤20¤60¤21¤4.6¤22¤6.2¤19¤#26306B\"/>¤13¤59.6¤20¤57.8\" r=\"1.5¤19¤#FFFFFF\"/></g>¤12¤61¤20¤70.82¤21¤7.36¤22¤7.75¤14¤ga19to)\"/></g><path d=\"M45.50 70.00Q50.00 72.03 54.50 70.00\"¤8¤#26306B¤15¤2\"¤7¤/></g></g></g><g fill=\"#4C6FFF\"></g></svg>"}}});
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
// 干什么：画 avatar/model（正面造型，24/28/40/56/100 五个尺寸 × 浅深底）、avatar/params（几何参数与通道标注）、avatar/tap（点击反馈）
// 怎么跑：sh soul-avatar-run.sh soul-avatar-pages-a@pages-a
// 需要：out/soul-avatar-geom-pages-a.js（soul-avatar-gen.ts 生成）
const SIZES = [24, 28, 40, 56, 100];
// ---- avatar/model
{
  const f = await top("avatar/model", 0, 0, 1600, 560);
  T(f, "avatar/model · 云团（原创造型）", 40, 32, 20, INK, BD);
  T(f, "比高略宽的软团子，平底能坐稳；头顶一缕卷毛是主要表情部件；竖椭圆深靛色眼睛带高光；细线嘴；腮红只在开心类 mood 出现；没有手脚。", 40, 66, 13, GREY, R, { w: 1500 });
  rect(f, 40, 110, 740, 400, "#F6F7FA", 16, "浅色底");
  rect(f, 820, 110, 740, 400, DARK, 16, "深色底");
  [[SOUL.model.light, 40, INK], [SOUL.model.dark, 820, "#E8EAF0"]].forEach(([svg, x0, c]) => {
    let x = x0 + 40;
    SIZES.forEach(s => { A(f, svg, x, 300 - s / 2, s, `${s}px`); T(f, `${s}`, x, 300 + 60, 12, c, MD); x += s + 56; });
    T(f, x0 === 40 ? "浅色" : "深色", x0 + 40, 140, 14, c, BD);
    T(f, "24 · 28 · 40：compact（不画旁挂粒子）；56：web 顶部栏；100：大图", x0 + 40, 440, 12, x0 === 40 ? GREY : "#A6ABB5", R, { w: 660 });
  });
}
// ---- avatar/params
{
  const S = SOUL.shape, P = SOUL.palette.light;
  const f = await top("avatar/params", 0, 620, 1600, 1000);
  T(f, "avatar/params · 几何参数与表情通道（viewBox 100 × 100）", 40, 32, 20, INK, BD);
  rect(f, 40, 90, 520, 520, "#F6F7FA", 16, "大图底");
  A(f, SOUL.model.light, 60, 110, 480, "形象 480");
  const k = 4.8, ox = 60, oy = 110;
  const mark = (x, y, label) => { const d = figma.createEllipse(); d.resize(8, 8); d.x = ox + x * k - 4; d.y = oy + y * k - 4; d.fills = [solid("#FF5A5F")]; f.appendChild(d); T(f, label, ox + x * k + 8, oy + y * k - 9, 11, "#C2272D", MD); };
  mark(S.body_cx, S.body_base_y, "body_base_y");
  mark(S.body_cx - S.body_w / 2, S.body_base_y - S.body_h * 0.42, "body_w 左缘");
  mark(S.body_cx, S.body_base_y - S.body_h, "body_h 顶");
  mark(S.body_cx + S.eye_dx, S.eye_y, "eye_dx / eye_y");
  mark(S.body_cx, S.mouth_y, "mouth_y");
  mark(S.body_cx + S.blush_dx, S.blush_y, "blush");
  const rows = [
    ["身体", `body_w ${S.body_w} · body_h ${S.body_h} · body_base_y ${S.body_base_y} · 顶部圆度 ${S.body_top_round} · 底部压平 ${S.body_bottom_flat}`],
    ["卷毛", `curl_len ${S.curl_len} · curl_turns ${S.curl_turns} · curl_width ${S.curl_width}`],
    ["眼睛", `eye_dx ${S.eye_dx} · eye_y ${S.eye_y} · eye_rx ${S.eye_rx} · eye_ry ${S.eye_ry} · 高光 r ${S.eye_hi_r}`],
    ["嘴", `mouth_y ${S.mouth_y} · mouth_w ${S.mouth_w} · 线宽 ${S.mouth_stroke}`],
    ["腮红", `blush_dx ${S.blush_dx} · blush_y ${S.blush_y} · ${S.blush_rx} × ${S.blush_ry} · 透明度 ${S.blush_alpha}`],
    ["底盘与影子", `disc_r ${S.disc_r} · shadow_y ${S.shadow_y} · shadow_rx ${S.shadow_rx}`],
    ["配色（浅）", `身体 ${P.body_top} → ${P.body_bottom} · 卷毛 ${P.curl} · 眼 ${P.eye} · 腮红 ${P.blush} · 底盘 ${P.disc}`],
  ];
  T(f, "几何（policies/avatar.toml [shape]）", 600, 90, 15, INK, BD);
  rows.forEach(([a, b], i) => { T(f, a, 600, 124 + i * 40, 13, INK, MD); T(f, b, 720, 124 + i * 40, 13, GREY, R, { w: 840 }); });
  T(f, "表情通道（每个 mood 写目标值，强度 0–1 缩放）", 600, 430, 15, INK, BD);
  const ch = [
    ["eye_open · eye_smile · eye_scale", "眼睛开合、笑眼（下方弧遮挡）、放大"], ["lid · lid_l / lid_r · lid_tilt", "眼睑下垂与倾斜（担心内高外低）"],
    ["gaze · gaze_sweep", "视线偏移（±1.6 / ±1.2 px）与思考时的上扫"], ["mouth_curve · open · round · skew · w", "嘴弯度、张嘴、圆口、歪嘴、宽度"],
    ["blush · desat", "腮红、身体降饱和（难过）"], ["float · tilt · stretch · lean · hop · tick", "幅度类循环：浮动、摆、拉伸、晃、跳、顿点"],
    ["curl_droop · curl_wiggle", "卷毛耷拉与摆角"], ["fx", "旁挂：三点、绕行小点、星星、z、闪光、爱心、晕"],
  ];
  ch.forEach(([a, b], i) => { T(f, a, 600, 464 + i * 34, 12, INK, MD); T(f, b, 920, 464 + i * 34, 12, GREY); });
  T(f, "强度：幅度类 × lerp(0.35, 1, intensity)，表情类 × lerp(0.6, 1, intensity)，再乘降级档上限。造型数值是默认值，改 avatar.toml 后重新生成本页。", 40, 650, 12, GREY, R, { w: 1500 });
}
// ---- avatar/tap
{
  const f = await top("avatar/tap", 1700, 0, 1500, 560);
  T(f, "avatar/tap · 点击形象", 40, 32, 20, INK, BD);
  T(f, "先播反应，再交给宿主（顶部栏的点击）；3 s 内连点计数。点击只是本地反馈，不告诉模型。", 40, 66, 13, GREY, R, { w: 1400 });
  const items = [
    ["hop", "单击 · 小跳", "平静时随机三选一，相邻两次不同"], ["wink", "单击 · 眨单眼", ""], ["wave", "单击 · 挥动", ""],
    ["hearts", "第 3 次 · 冒爱心", "开心、腮红"], ["dizzy", "第 6 次起 · 晕", "再点延长，结束摇一下"],
    ["busy", "忙时 · 看一眼", "思考、工作中不打断"], ["calm", "担心 / 难过 · 点头", "安静的回应"], ["sleepy", "困 · 吓一跳", "醒 1.5 s"],
  ];
  items.forEach(([k, a, b], i) => cell(f, SOUL.tap[k], 40 + (i % 4) * 360, 120 + Math.floor(i / 4) * 220, 120, a, b));
}
await styled();
return { ok: true, shots: shotList() };
