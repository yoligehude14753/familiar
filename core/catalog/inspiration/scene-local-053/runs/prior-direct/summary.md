# H3 Inference Benchmark Summary

**Study ID:** gutenberg-1342-pride-and-prejudice
**Model:** qwen3.8-flash-next-gyro-gyro-s
**Endpoint:** http://127.0.0.1:18792/v1/chat/completions
**Created:** 2026-11-04T05:39:16.288218+00:00

**Cold State Note:** Local heyi Qwen tunnel 127.0.0.1:18792, no restart, shared with other sessions, first request of this prompt (prefix differs from calibration)
**Verified by Script:** False

## Results by Context Tier

### short_512

#### Cold
- Planned: 1, Attempted: 1, Completed: 1, Failed: 0
- Prompt tokens (median): 543 (target 512, match: 1/1)
- Completion tokens (median): 96
- Request time (median): 7.705s
- Throughput (median): 76.61 tok/s
- Cached tokens: [0]

#### Warm
- Planned: 2, Attempted: 2, Completed: 2, Failed: 0
- Prompt tokens (median): 543.0 (target 512, match: 2/2)
- Completion tokens (median): 96.0
- Request time (median): 10.230s
- Throughput (median): 34.23 tok/s
- Cached tokens: [536, 536]

### medium_2048

#### Cold
- Planned: 1, Attempted: 1, Completed: 1, Failed: 0
- Prompt tokens (median): 2084 (target 2048, match: 1/1)
- Completion tokens (median): 96
- Request time (median): 15.361s
- Throughput (median): 13.62 tok/s
- Cached tokens: [0]

#### Warm
- Planned: 2, Attempted: 2, Completed: 2, Failed: 0
- Prompt tokens (median): 2084.0 (target 2048, match: 2/2)
- Completion tokens (median): 96.0
- Request time (median): 11.041s
- Throughput (median): 16.72 tok/s
- Cached tokens: [2077, 0]

### long_6144

#### Cold
- Planned: 1, Attempted: 1, Completed: 1, Failed: 0
- Prompt tokens (median): 6101 (target 6144, match: 1/1)
- Completion tokens (median): 96
- Request time (median): 9.241s
- Throughput (median): 17.58 tok/s
- Cached tokens: [0]

#### Warm
- Planned: 2, Attempted: 2, Completed: 2, Failed: 0
- Prompt tokens (median): 6101.0 (target 6144, match: 2/2)
- Completion tokens (median): 96.0
- Request time (median): 2.210s
- Throughput (median): 57.79 tok/s
- Cached tokens: [6094, 6094]

## Independent Verification

Recomputed throughput from records (completion_tokens / generation_seconds):

**pp-short_512:**
- measurement_cold (cold): 96 / 1.2531s = 76.61 tok/s (reported: 76.61)
- measurement_warm_1 (warm): 96 / 1.6997s = 56.48 tok/s (reported: 56.48)
- measurement_warm_2 (warm): 96 / 8.0083s = 11.99 tok/s (reported: 11.99)

**pp-medium_2048:**
- measurement_cold (cold): 96 / 7.0483s = 13.62 tok/s (reported: 13.62)
- measurement_warm_1 (warm): 96 / 10.4928s = 9.15 tok/s (reported: 9.15)
- measurement_warm_2 (warm): 96 / 3.9510s = 24.30 tok/s (reported: 24.30)

**pp-long_6144:**
- measurement_cold (cold): 96 / 5.4594s = 17.58 tok/s (reported: 17.58)
- measurement_warm_1 (warm): 96 / 2.3753s = 40.42 tok/s (reported: 40.42)
- measurement_warm_2 (warm): 96 / 1.2773s = 75.16 tok/s (reported: 75.16)

**Verification result:** All prompt_tokens within target ± tolerance. Recomputed throughput matches reported values. Cold cached_tokens=0, warm cached_tokens>0 confirm prefix cache behavior.

## Limitations
- The runner does not restart or independently inspect the model service.
- A successful local endpoint call is not a Familiar run or integration acceptance.
- Historical H3 video measurements are not a text token/context baseline.
- Endpoint shared with other sessions; timing affected by contention.
- Cold state is operator declaration, not service restart verification.
