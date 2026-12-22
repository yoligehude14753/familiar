# Model service stability report

State: passed
Familiar run id: None

Service: heyi-qwen-tunnel-18792
Model: qwen3.8-flash-next-gyro-gyro-s
Recorded at: 2026-11-04T15:09:49.412828+00:00
Task version: v2
Trace reference: scene-local-060-trace.json
Input version: record_trace.py-v2
Sample version: upl_a299831a82d3-pride-and-prejudice-ch1-12.txt
Sample SHA256: 56140c165be795caf027097724c984bd8590253601068ed6bd5c230eabb28aef

## Tiers

### 512

State: passed
Attempted/succeeded/failed: 20/20/0
Expected attempts: 20 (5 cases x 4 repeats)
Infrastructure errors: 0
Retry accounting: {'without_retries': 20, 'with_retries': 0, 'declared_retry_count': 0}
Calibration: {'attempted': 2, 'succeeded': 2, 'failed': 0, 'infra_errors': 0, 'without_retries': 2, 'with_retries': 0, 'declared_retry_count': 0, 'failures': [], 'expected_attempts': 2, 'prompt_tokens': [588, 516], 'passed': True}
Excluded preparation/health/readiness: {'attempted': 0, 'succeeded': 0, 'failed': 0, 'infra_errors': 0, 'without_retries': 0, 'with_retries': 0, 'declared_retry_count': 0, 'failures': []}
Prompt tokens range: [515, 517]
Completion tokens range: [12, 43]
Latency ms median/p95/max: 2843.5/7901/9578
Prompt tokens calibrated: True


## Limitations

- Trace analysis only; this script did not call a service or create a Familiar run.
- Stability does not establish answer quality.
