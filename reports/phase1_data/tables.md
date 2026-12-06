## Measurements

| Config | Fits? | RAM used (GB) | VRAM (GB) | Cold TTFT at fill | Warm TTFT | Gen tok/s | Prompt tok/s |
|---|---|---|---|---|---|---|---|
| FINAL_gemmaE4b-q5__16k | yes | 4.4 | 4.1 | 7.52 s (15765 tok) | 2.91 s | 43.3 | 3122 |
| FINAL_gemmaE4b-q5__8k | yes | 3.7 | 3.9 | 2.87 s (7634 tok) | 0.70 s | 45.9 | 3330 |
| gemma12b-iq4__16k | **no**: VRAM 7812 MiB of 8188 | | | | | | |
| gemma12b-iq4__16k_cms256 | **no**: VRAM 7891 MiB of 8188 | | | | | | |
| gemma12b-iq4__16k_faoff | **no**: VRAM 7824 MiB of 8188 | | | | | | |
| gemma12b-iq4__16k_faon | **no**: VRAM 7841 MiB of 8188 | | | | | | |
| gemma12b-iq4__16k_kvq8 | yes | 3.6 | 7.0 | 15.35 s (15769 tok) | 3.07 s | 28.4 | 1212 |
| gemma12b-iq4__8k | **no**: VRAM 7821 MiB of 8188 | | | | | | |
| gemma12b-iq4__8k_faon | **no**: VRAM 7842 MiB of 8188 | | | | | | |
| gemmaE4b-q4__16k | yes | 3.5 | 3.6 | 6.19 s (15765 tok) | 2.92 s | 48.2 | 4185 |
| gemmaE4b-q4__16k_faoff | yes | 3.3 | 4.1 | 6.85 s (15765 tok) | 2.62 s | 44.5 | 3602 |
| gemmaE4b-q4__16k_kvq8 | yes | 2.8 | 3.5 | 6.13 s (15765 tok) | 2.63 s | 42.3 | 4223 |
| gemmaE4b-q4__8k | yes | 3.2 | 3.4 | 2.31 s (7634 tok) | 0.65 s | 50.8 | 4397 |
| gemmaE4b-q5__16k | yes | 3.6 | 4.1 | 6.30 s (15765 tok) | 2.71 s | 43.6 | 4098 |
| gemmaE4b-q5__16k_cms256 | yes | 3.7 | 4.1 | | | | |
| gemmaE4b-q5__16k_faoff | yes | 3.4 | 4.5 | 6.36 s (15765 tok) | 2.80 s | 40.8 | 4061 |
| gemmaE4b-q5__16k_kvq8 | yes | 3.4 | 4.0 | 6.35 s (15765 tok) | 3.01 s | 38.9 | 3995 |
| gemmaE4b-q5__8k | yes | 3.3 | 3.9 | 2.24 s (7634 tok) | 0.65 s | 46.1 | 4659 |
| ministral8b-q4__16k | **no**: VRAM 7804 MiB of 8188 | | | | | | |
| ministral8b-q4__16k_faoff | **no**: VRAM 7830 MiB of 8188 | | | | | | |
| ministral8b-q4__16k_kvq8 | yes | 1.3 | 7.1 | 8.88 s (15852 tok) | 0.17 s | 31.8 | 1770 |
| ministral8b-q4__8k | yes | 0.9 | 6.9 | 3.69 s (7663 tok) | 0.09 s | 36.1 | 2123 |
| ministral8b-q5__16k | **spilled** | 4.9 | 6.9 | 175.71 s (15852 tok) | 0.44 s | 1.1 | 88 |
| ministral8b-q5__16k_faoff | **no**: VRAM 7870 MiB of 8188 | | | | | | |
| ministral8b-q5__16k_kvq8 | **no**: VRAM 7844 MiB of 8188 | | | | | | |
| ministral8b-q5__8k | **spilled** | 1.9 | 6.9 | 39.52 s (7663 tok) | 0.19 s | 4.4 | 194 |
| qwen9b-q4__16k | yes | 2.4 | 6.1 | 7.23 s (15754 tok) | 0.28 s | 36.8 | 2178 |
| qwen9b-q4__16k_cms256 | yes | 2.4 | 6.1 | | | | |
| qwen9b-q4__16k_faoff | yes | 2.4 | 6.2 | 32.20 s (15754 tok) | 0.43 s | 34.8 | 492 |
| qwen9b-q4__16k_kvq8 | yes | 2.3 | 5.7 | 7.35 s (15754 tok) | 0.29 s | 37.5 | 2145 |
| qwen9b-q4__8k | yes | 1.4 | 5.7 | 6.45 s (7644 tok) | 0.29 s | 38.4 | 1209 |
| qwen9b-q5__16k | yes | 2.3 | 6.8 | 7.46 s (15754 tok) | 0.27 s | 33.3 | 2105 |
| qwen9b-q5__16k_faoff | **no**: VRAM 7862 MiB of 8188 | | | | | | |
| qwen9b-q5__16k_kvq8 | yes | 2.5 | 6.7 | 7.60 s (15754 tok) | 0.29 s | 33.8 | 2077 |
| qwen9b-q5__8k | yes | 1.7 | 6.3 | 3.64 s (7644 tok) | 0.26 s | 34.5 | 2137 |

## Prompt cache reuse

| Config | Turns 2-5: tokens reprocessed (TTFT) | Regenerate | Edit msg 12 back: reprocessed / tokens after edit (TTFT) |
|---|---|---|---|
| FINAL_gemmaE4b-q5__16k | 22, 22, 18, 18 (max 0.56 s) | 1 (0.50 s) | 593 / 387 (0.72 s) |
| gemma12b-iq4__16k_kvq8 | 93, 79, 77, 72 (max 0.85 s) | 1 (0.63 s) | 825 / 434 (1.57 s) |
| gemmaE4b-q4__16k | 22, 22, 18, 18 (max 0.60 s) | 1 (0.52 s) | 752 / 361 (0.76 s) |
| gemmaE4b-q4__16k_kvq8 | 22, 22, 18, 18 (max 0.53 s) | 1 (0.51 s) | 756 / 365 (0.69 s) |
| gemmaE4b-q5__16k | 22, 22, 18, 18 (max 0.58 s) | 1 (0.50 s) | 719 / 328 (0.73 s) |
| gemmaE4b-q5__16k_cms256 | 22, 22, 18, 18 (max 0.60 s) | 1 (0.53 s) | 332 / 361 (0.69 s) |
| gemmaE4b-q5__16k_kvq8 | 22, 22, 18, 18 (max 0.55 s) | 1 (0.50 s) | 777 / 386 (0.72 s) |
| ministral8b-q4__16k_kvq8 | 15, 16, 11, 11 (max 0.11 s) | 1 (0.13 s) | 322 / 352 (0.21 s) |
| ministral8b-q5__16k | 15, 16, 11, 11 (max 0.27 s) | 1 (0.47 s) | 369 / 399 (3.56 s) |
| qwen9b-q4__16k | 91, 76, 70, 76 (max 0.26 s) | 4 (0.11 s) | 816 / 424 (0.57 s) |
| qwen9b-q4__16k_cms256 | 87, 91, 108, 94 (max 0.24 s) | 4 (0.11 s) | 760 / 491 (0.65 s) |
| qwen9b-q4__16k_kvq8 | 81, 68, 68, 73 (max 0.24 s) | 4 (0.12 s) | 793 / 401 (0.55 s) |
| qwen9b-q5__16k | 73, 86, 104, 73 (max 0.27 s) | 4 (0.12 s) | 839 / 447 (0.63 s) |
| qwen9b-q5__16k_kvq8 | 74, 81, 77, 85 (max 0.25 s) | 4 (0.12 s) | 820 / 428 (0.63 s) |

## Blind-graded quality

| Config | Tests passed /20 | Perfect format | Wrote user's character | Knowledge leak | Voice (1-5) | Prose (1-5) |
|---|---|---|---|---|---|---|
| gemmaE4b-q4__16k_kvq8 | 19/20 | 15/20 | 0/20 | 0/20 | 3.90 | 3.15 |
| qwen9b-q5__16k_kvq8 | 18/20 | 15/20 | 0/20 | 1/20 | 3.80 | 3.20 |
| gemmaE4b-q4__16k | 18/20 | 18/20 | 0/20 | 0/20 | 3.80 | 3.05 |
| gemmaE4b-q5__16k | 18/20 | 17/20 | 0/20 | 0/20 | 3.90 | 3.00 |
| gemmaE4b-q5__16k_kvq8 | 18/20 | 14/20 | 0/20 | 0/20 | 3.75 | 2.95 |
| gemma12b-iq4__16k_kvq8 | 17/20 | 20/20 | 0/20 | 0/20 | 4.10 | 3.40 |
| qwen9b-q5__16k | 17/20 | 18/20 | 2/20 | 0/20 | 3.65 | 3.10 |
| qwen9b-q4__16k | 17/20 | 16/20 | 1/20 | 1/20 | 3.60 | 2.95 |
| qwen9b-q4__16k_kvq8 | 16/20 | 12/20 | 0/20 | 0/20 | 3.75 | 3.10 |
| ministral8b-q5__16k | 14/20 | 2/20 | 2/20 | 1/20 | 2.90 | 2.15 |
| ministral8b-q4__16k_kvq8 | 12/20 | 3/20 | 3/20 | 0/20 | 2.75 | 2.25 |
