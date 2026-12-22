# 模型基准成绩册

仅导入原生结果。未调用模型，未运行评分器，非 Familiar run。
不产生跨基准总分。所有本地输出保持私密，publish_state=blocked。

模型与版本：{"model": {"id": "Qwen/Qwen2.5-7B-Instruct", "route": "hf:Qwen/Qwen2.5-7B-Instruct@acbd96531cda22292a3ceaa67e984955d3965282"}, "recorded_at": "2024-09-19T15:38:34.757936+00:00", "task_version": "d4631ea6"}

## leaderboard_ifeval
选择范围：541，仅本次选择，不代表官方全量题库。
选择版本：{"version": "versions/leaderboard_ifeval=2.0; task_hashes/leaderboard_ifeval=d2fc571f315bdf4696f87d78de173c3158458e7164f014fc145c2ec96613e725", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "count_pointer": "/n-samples/leaderboard_ifeval/effective"}
评分器：{"name": "lm-evaluation-harness", "revision": "d4631ea6"}
原生状态：SCORED_NATIVE。核验状态：blocked。
原因：None
计数与独立单位：{"effective": {"value": 541, "unit": "tasks"}}
指标：{"name": "prompt_level_strict_acc,none", "scope": "selected_native", "unit": "tasks", "value": 0.7208872458410351, "numerator": null, "denominator": 541, "source": {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "pointer": "/results/leaderboard_ifeval/prompt_level_strict_acc,none", "denominator_pointer": "/n-samples/leaderboard_ifeval/effective"}, "verification": "field_matched"}
指标：{"name": "inst_level_strict_acc,none", "scope": "selected_native", "unit": "tasks", "value": 0.7961630695443646, "numerator": null, "denominator": null, "source": {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "pointer": "/results/leaderboard_ifeval/inst_level_strict_acc,none"}, "verification": "blocked"}
可回放证据引用与哈希：[{"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "native_result", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}, {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "selection", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}]
阻塞：[{"code": "denominator_missing", "detail": "inst_level_strict_acc,none"}]

## leaderboard_gpqa_diamond
选择范围：198，仅本次选择，不代表官方全量题库。
选择版本：{"version": "versions/leaderboard_gpqa_diamond=1.0; task_hashes/leaderboard_gpqa_diamond=0f251e8671943471f3be5f464fd77125e43497d6254f470de00fb0b94ad6d6c3", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "count_pointer": "/n-samples/leaderboard_gpqa_diamond/effective"}
评分器：{"name": "lm-evaluation-harness", "revision": "d4631ea6"}
原生状态：SCORED_NATIVE。核验状态：field_checks_passed。
原因：None
计数与独立单位：{"effective": {"value": 198, "unit": "tasks"}}
指标：{"name": "acc_norm,none", "scope": "selected_native", "unit": "tasks", "value": 0.29292929292929293, "numerator": null, "denominator": 198, "source": {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "pointer": "/results/leaderboard_gpqa_diamond/acc_norm,none", "denominator_pointer": "/n-samples/leaderboard_gpqa_diamond/effective"}, "verification": "field_matched"}
可回放证据引用与哈希：[{"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "native_result", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}, {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "selection", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}]
阻塞：[]

## leaderboard_math_algebra_hard
选择范围：307，仅本次选择，不代表官方全量题库。
选择版本：{"version": "versions/leaderboard_math_algebra_hard=3.0; task_hashes/leaderboard_math_algebra_hard=258324124ca02fdfe2759ddfa69aea8809999a583b3c494a8d8d0ac6791a8f83", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "count_pointer": "/n-samples/leaderboard_math_algebra_hard/effective"}
评分器：{"name": "lm-evaluation-harness", "revision": "d4631ea6"}
原生状态：SCORED_NATIVE。核验状态：field_checks_passed。
原因：None
计数与独立单位：{"effective": {"value": 307, "unit": "tasks"}}
指标：{"name": "exact_match,none", "scope": "selected_native", "unit": "tasks", "value": 0.7850162866449512, "numerator": null, "denominator": 307, "source": {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "pointer": "/results/leaderboard_math_algebra_hard/exact_match,none", "denominator_pointer": "/n-samples/leaderboard_math_algebra_hard/effective"}, "verification": "field_matched"}
可回放证据引用与哈希：[{"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "native_result", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}, {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "selection", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}]
阻塞：[]

## leaderboard_mmlu_pro
选择范围：12032，仅本次选择，不代表官方全量题库。
选择版本：{"version": "versions/leaderboard_mmlu_pro=0.1; task_hashes/leaderboard_mmlu_pro=c58e71a3ab2134cbb5a42d31cd222d7ccc995791f0c9872f7fd0dd59784f3814", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "count_pointer": "/n-samples/leaderboard_mmlu_pro/effective"}
评分器：{"name": "lm-evaluation-harness", "revision": "d4631ea6"}
原生状态：SCORED_NATIVE。核验状态：field_checks_passed。
原因：None
计数与独立单位：{"effective": {"value": 12032, "unit": "tasks"}}
指标：{"name": "acc,none", "scope": "selected_native", "unit": "tasks", "value": 0.4286901595744681, "numerator": null, "denominator": 12032, "source": {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "pointer": "/results/leaderboard_mmlu_pro/acc,none", "denominator_pointer": "/n-samples/leaderboard_mmlu_pro/effective"}, "verification": "field_matched"}
可回放证据引用与哈希：[{"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "native_result", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}, {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "selection", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}]
阻塞：[]

## leaderboard_musr_team_allocation
选择范围：250，仅本次选择，不代表官方全量题库。
选择版本：{"version": "versions/leaderboard_musr_team_allocation=1.0; task_hashes/leaderboard_musr_team_allocation=5802dd247b6ea25b8f3c110137b528d7d19282b190b7e95b2d9e1252fedc1027", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "count_pointer": "/n-samples/leaderboard_musr_team_allocation/effective"}
评分器：{"name": "lm-evaluation-harness", "revision": "d4631ea6"}
原生状态：SCORED_NATIVE。核验状态：field_checks_passed。
原因：None
计数与独立单位：{"effective": {"value": 250, "unit": "tasks"}}
指标：{"name": "acc_norm,none", "scope": "selected_native", "unit": "tasks", "value": 0.448, "numerator": null, "denominator": 250, "source": {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "pointer": "/results/leaderboard_musr_team_allocation/acc_norm,none", "denominator_pointer": "/n-samples/leaderboard_musr_team_allocation/effective"}, "verification": "field_matched"}
可回放证据引用与哈希：[{"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "native_result", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}, {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "selection", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}]
阻塞：[]

## leaderboard_bbh_navigate
选择范围：250，仅本次选择，不代表官方全量题库。
选择版本：{"version": "versions/leaderboard_bbh_navigate=0.0; task_hashes/leaderboard_bbh_navigate=148c4c98cfe7e3b5bfca9c321b895b2dee1456e297d4974c9af5f151aace8dcb", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "count_pointer": "/n-samples/leaderboard_bbh_navigate/effective"}
评分器：{"name": "lm-evaluation-harness", "revision": "d4631ea6"}
原生状态：SCORED_NATIVE。核验状态：field_checks_passed。
原因：None
计数与独立单位：{"effective": {"value": 250, "unit": "tasks"}}
指标：{"name": "acc_norm,none", "scope": "selected_native", "unit": "tasks", "value": 0.692, "numerator": null, "denominator": 250, "source": {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "pointer": "/results/leaderboard_bbh_navigate/acc_norm,none", "denominator_pointer": "/n-samples/leaderboard_bbh_navigate/effective"}, "verification": "field_matched"}
可回放证据引用与哈希：[{"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "native_result", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}, {"path": "upl_85374b9e4616-qwen2.5-7b-instruct_results_2025-02-13T18-27-04.338360.json", "sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "role": "selection", "observed_sha256": "c559be98cf278c0e9e5ff609393d4ab1bc372c84c805a4819f6ba6641fdf2704", "available": true}]
阻塞：[]

## 全局缺口
[]
