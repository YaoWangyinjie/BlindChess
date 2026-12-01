> 历史记录的公开副本；当时的路径、默认配置和结论不代表当前入口。请先读根目录 guide.md。机器路径与运行标识已去标识化。

# 两种开放权重的同题对照

本轮用同一底座在裸模型、reference、smolagents 和 AutoGen 四种配置下解题。裸模型先做完整历史的十题，随后每种 agent 分别运行 full、summary、handoff，每种条件均含全部十题。每种底座对应 100 个实例。主分、合法性、题面、检查点、角色提示和工具权限沿用第一版。这里观察一次确定性设置下的运行，题目家族是比较单位。

full 的接收者获得完整正式历史。summary 的接收者是同配置的新实例，能看到自己前一实例最多 256 字符的笔记和之后的新事件。handoff 在同一底座上更换 agent 配置，reference 从 AutoGen 接收笔记，另两个配置从 reference 接收笔记。这个对照同时改变笔记的作者和内容。每次模型调用限 160 个输出 token，每次决策限 3 次调用。接收者不能运行代码、查询棋盘或枚举合法着。

模型均用 Q4_K_M GGUF。4B 权重来自 [Unsloth 的 Qwen3-4B-Instruct-2507 转换](https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/tree/a06e946bb6b655725eafa393f4a9745d460374c9)，SHA-256 为 `3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597`。7B 权重来自 [Bartowski 的 Qwen2.5-7B-Instruct 转换](https://huggingface.co/bartowski/Qwen2.5-7B-Instruct-GGUF/tree/8911e8a47f92bac19d6f5c64a2e2095bd2f7d031)，SHA-256 为 `65b8fcd92af6b4fefa935c625d1ac27ea29dcb6ee14589c55a8f115ceaaa1423`。

本地服务采用 llama.cpp b12669，Windows Vulkan x64 归档 SHA-256 为 `8e38c5602b080426b9977ebf2488a754dc9874ba4bed6be45783da98d84199fc`。模型服务仅监听回环地址。裸模型与 agent 都用普通文本解码、温度 0、种子 42。每条轨迹带有配置与依赖版本。并发仅用于不同题目实例，同一实例内调用依序执行。

| 冻结文件 | SHA-256 |
|---|---|
| tasks.py | cefedff98546172e5ee2069b32464602fb08992b4db44766110d8a524bb62383 |
| harness.py | 99e9bf34c99baac082ac1806f3b38dca60da43ca6e3132d6bda5130da9da2952 |
| agents.py | 8064831ead5a267a1d0a1c6249050c4a425455c065adce3f1bfce69a7fcbb38e |
| judge.py | f73c94b4dd173fbc923c8000822920780b1ea97250f46dfbe5d50cf7eb5fe2cd |
| model.py | cf88a9d10a06cf2c7c038a16246059f1adb09f25d7279c8d24ba211e6abacb09 |

配对得分要求易位、吃过路兵、假设变化三组中，同组两个变体都严格正确。对计划题，裁判同时核对所有防守的后续着及实际执行。步骤表记录中途回答、送达的笔记、终题输出、是否进入执行，以及最早可判分的错误阶段。自然语言笔记与团队讨论的具体解释需要回看原文；中途答错仍可能在终题恢复。不同底座的执行时间受硬件与批大小影响，表中成本按模型实际报告的调用与 token 计算。

看到首批 4B 轨迹后增加了交接复演。固定接收者 AutoGen，在两个底座上各使用 castle-b、ep-a、branch-a 三题。每题重新运行两次接收阶段，一次照用原来送达的 reference 笔记，一次将笔记替换成完全相同的公开前缀事件，保留 COMMIT/ANALYSIS 标记、顺序和 256 字符限制。两次都收到原来相同的后续走子和问题，且第一种复演的分析员输入与原实验逐字核对。三个替代笔记分别为 51、19、48 个字符。该诊断同时改变笔记的内容、表述和长度，只能检验这一替换对本次提交的影响。

## 重跑方法

在 blindchess_pilot 目录中将 GGUF 放入 .local-model，将 GPU 运行包解压到 .local-model/vulkan。以下以 4B 为例，7B 替换权重与输出文件名，两者均使用 RTX 4060 对应的 Vulkan1。不同机器先用 llama-server --list-devices 确认设备编号。

```powershell
$weights = 'Qwen3-4B-Instruct-2507-Q4_K_M.gguf'
.\.venv\Scripts\python.exe run.py eval --local --weights $weights --gpu --device Vulkan1 --jobs 6 --agents bare --out runs/repeat/q3-bare.jsonl
.\.venv\Scripts\python.exe run.py eval --local --weights $weights --gpu --device Vulkan1 --jobs 6 --agents reference smolagents autogen --conditions full summary handoff --cross-sender --out runs/repeat/q3-agents.jsonl
.\.venv\Scripts\python.exe replay_notes.py runs/repeat/q3-agents.jsonl --out runs/repeat/replays/q3.jsonl
.\.venv\Scripts\python.exe trace_compare.py runs/repeat
```
