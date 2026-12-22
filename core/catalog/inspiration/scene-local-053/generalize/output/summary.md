# Generalization Run: Moby Dick

**Study ID:** gutenberg-2701-moby-dick
**Model:** qwen3.8-flash-next-gyro-gyro-s
**Created:** 2026-11-04T05:42:24.458200+00:00

## Results

### short_512

#### Cold
- Completed: 1/1, Failed: 0
- Prompt tokens: 481 (target 512, match: 1/1)
- Throughput: 11.83 tok/s
- Cached: [0]

#### Warm
- Completed: 2/2, Failed: 0
- Prompt tokens: 481.0 (target 512, match: 2/2)
- Throughput: 21.61 tok/s
- Cached: [474, 474]

### medium_2048

#### Cold
- Completed: 1/1, Failed: 0
- Prompt tokens: 2072 (target 2048, match: 1/1)
- Throughput: 11.83 tok/s
- Cached: [0]

#### Warm
- Completed: 2/2, Failed: 0
- Prompt tokens: 2072.0 (target 2048, match: 2/2)
- Throughput: 14.11 tok/s
- Cached: [2065, 2065]

### long_6144

#### Cold
- Completed: 1/1, Failed: 0
- Prompt tokens: 6007 (target 6144, match: 1/1)
- Throughput: 17.60 tok/s
- Cached: [0]

#### Warm
- Completed: 2/2, Failed: 0
- Prompt tokens: 6007.0 (target 6144, match: 2/2)
- Throughput: 17.55 tok/s
- Cached: [6000, 6000]

## Independent Verification

**md-short_512:**
- cold: 86/7.2690s = 11.83 tok/s
- warm: 86/3.3690s = 25.53 tok/s
- warm: 86/4.8613s = 17.69 tok/s

**md-medium_2048:**
- cold: 96/8.1163s = 11.83 tok/s
- warm: 96/5.5795s = 17.21 tok/s
- warm: 96/8.7210s = 11.01 tok/s

**md-long_6144:**
- cold: 96/5.4553s = 17.60 tok/s
- warm: 96/6.2642s = 15.33 tok/s
- warm: 96/4.8545s = 19.78 tok/s

**Result:** All targets matched, throughput recomputed correctly, cold=0 warm>0 cached tokens.
