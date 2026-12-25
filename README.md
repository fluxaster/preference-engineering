<p align="center">
  <img src="assets/icon.svg" width="120" height="120" alt="偏好工程图标">
</p>

<h1 align="center">偏好工程</h1>

<p align="center"><b>从历史对话中整理个人标准，供 AI 在新任务中按需读取</b></p>

<p align="center">哔哩哔哩介绍视频：<a href="https://www.bilibili.com/video/BV1ESSuzeEru/">https://www.bilibili.com/video/BV1ESSuzeEru/</a></p>

<p align="center">
  <img src="https://img.shields.io/badge/版本-2.1-2F6FDE" alt="版本 2.1">
  <a href="https://github.com/fluxaster/preference-engineering/actions/workflows/test.yml"><img src="https://github.com/fluxaster/preference-engineering/actions/workflows/test.yml/badge.svg?branch=main" alt="自动测试状态"></a>
  <img src="https://img.shields.io/badge/支持-Claude_Code_·_Codex_CLI-2A8F5C" alt="支持 Claude Code 和 Codex CLI">
  <img src="https://img.shields.io/badge/平台-Windows_·_macOS_·_Linux-0A6EBD" alt="平台 Windows、macOS 和 Linux">
  <img src="https://img.shields.io/badge/Python-3.10+-B45309?logo=python&amp;logoColor=white" alt="Python 3.10 或更高版本">
  <a href="LICENSE"><img src="https://img.shields.io/badge/许可证-MIT-A3262A" alt="MIT 许可证"></a>
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#核心设计">核心设计</a> ·
  <a href="#系统架构">系统架构</a> ·
  <a href="#使用须知">使用须知</a> ·
  <a href="#作者与致谢">作者与致谢</a>
</p>

偏好工程是一套本地个人偏好管理框架，面向高频使用 AI、希望减少重复纠正的个人用户。它从历史对话及文件修改记录中提炼个人偏好与质量标准，建立可持续维护的偏好库，供 AI 在后续任务中按需读取。

在使用 AI 完成文案、代码、幻灯片和界面设计等任务时，用户往往需要通过多次修改，使结果符合自己的要求。这些修改意见未必会被后续会话保留，用户因而可能需要反复纠正同类问题。

本项目将个人偏好的整理与维护作为一项独立任务，投入一部分额外的 Token，从已经完成的工作中提炼可复用的个人标准，为后续任务提供更具体的判断依据。

## 核心设计

- **跨会话保留个人偏好。** 通过定时任务或手动触发，整理历史对话及文件修改记录，从中提取可复用的个人标准，保存至本地偏好库。
- **记录具体的判断标准。** 偏好条目可记录用户原话、修改前后的对比、具体要求和常见错误。整理规范要求条目具有充分的细节，使未接触过原始对话的 AI 也能据此执行。
- **支持视觉偏好的整理。** 涉及幻灯片、界面、图表等视觉设计的偏好条目可附正反对比图，并在规则中要求模型执行相关任务前查看图片。
- **按任务读取相关偏好。** 新会话通过简要的偏好目录了解已有条目，由模型根据当前任务判断是否读取具体细则。每条偏好均记录其不适用范围，为模型的判断提供依据。
- **独立维护个人偏好。** 通用操作步骤与个人偏好分开存放。偏好库支持条目的替换、删除和版本回滚，以适应个人标准的变化。

## 系统架构

![偏好工程系统架构](assets/architecture.svg)

## 快速开始

本项目为 Claude Code 和 Codex CLI 提供专门适配，其他智能体框架可使用通用模式，部分框架可能需要指定历史对话日志目录。

将以下指令发送给你当前使用的 AI，由其根据所在框架完成安装与配置。安装时会设置每日整理任务；使用 Codex CLI 时，需要在 `/hooks` 中确认一次提醒命令。

```text
请帮我安装并配置偏好工程项目：https://github.com/fluxaster/preference-engineering
请先克隆该仓库到本地，阅读其中的 AGENT_BOOTSTRAP.md，识别你当前所处的框架并按文档完成技能安装、规则配置和定时整理任务配置，完成后向我说明日常怎么用和维护。
```

初次安装时，偏好库为空。建议先选择近期完成的一项具有代表性的任务，整理相关历史会话，建立第一批偏好条目。此后可通过定时任务或手动整理更新偏好库。

详细使用方法及维护说明见 [USER_GUIDE.md](USER_GUIDE.md)。

## 使用须知

- 本机需要安装 Python 3.10 或更高版本。
- 偏好库、图片及整理日志均保存在本机。整理历史记录和读取偏好时，相关内容会进入当前所用 AI 的上下文。如果使用云端模型，这些内容将发送至相应的模型服务。
- 整理历史会话与读取偏好条目均会产生额外的 Token 用量。没有新对话时，每日整理任务不会启动 AI。
- 偏好的读取与执行依赖模型的判断和指令遵循能力。模型可能遗漏相关条目，或未能准确执行其中的要求。
- 不建议使用 `qwen4-35b-a3b` 等小参数模型。这类模型可能难以准确理解和执行较长的偏好细则。

## 目录结构

```text
preference-engineering/
├── README.md                              项目说明与快速开始
├── AGENT_BOOTSTRAP.md                     AI 安装与用户使用引导
├── USER_GUIDE.md                          用户使用与维护指南
├── LICENSE                                MIT 开源协议
├── assets/
│   ├── icon.svg                           项目图标，另有 PNG 版
│   ├── architecture.svg                   系统架构图
│   └── author-card.svg                    作者名片
├── personal-judgment/                     独立技能包
│   ├── SKILL.md                           技能说明与命令速查
│   ├── SHA256SUMS.txt                     核心程序文件校验清单
│   ├── references/
│   │   ├── study.md                       细粒度整理规范与四类示例
│   │   └── daily.md                       每日整理提示词
│   └── scripts/
│       ├── judge.py                       统一命令行入口
│       ├── pack.py                        文件校验与打包工具
│       └── judgment/                      核心程序与多框架适配代码
├── tests/                                 自动测试
└── dist/                                  独立技能压缩包与完整分发套件压缩包
```

## 参考文献

以下研究涉及上下文的增量维护、用户偏好的提取与更新、偏好的选择性使用及个性化对齐，为本项目的设计提供参考。

- [Agentic Context Engineering: Evolving Contexts for Self-Improving Language Models](https://arxiv.org/abs/2510.04618)，2025。研究上下文的结构化管理与增量更新。
- [Aligning LLM Agents by Learning Latent Preference from User Edits](https://arxiv.org/abs/2404.15269)，2024。研究从用户修改记录中学习个人偏好的方法。
- [HabitusMem: Belief Memory over Evolving User Preferences for LLM Agents](https://arxiv.org/abs/2611.25855)，2026。研究用户偏好的证据、适用范围及动态更新。
- [BenchPreS: A Benchmark for Context-Aware Personalized Preference Selectivity of Persistent-Memory LLMs](https://arxiv.org/abs/2603.16557)，2026。研究模型在不同情境下选择和使用个人偏好的能力。
- [How Does Personalized Memory Shape LLM Behavior? Benchmarking Rational Preference Utilization in Personalized Assistants](https://arxiv.org/abs/2601.16621)，2026。研究个性化记忆对模型行为的影响及偏好的合理使用。
- [PersonaAgent: Bridging Memory and Action for Personalized LLM Agents](https://arxiv.org/abs/2506.06254)，2025。研究个性化记忆与智能体行为之间的联系。
- [A Survey on Personalized Alignment -- The Missing Piece for Large Language Models in Real-World Applications](https://arxiv.org/abs/2503.17003)，2025。综述大语言模型的个性化对齐方法。
- [A Survey on Personalized and Pluralistic Preference Alignment in Large Language Models](https://arxiv.org/abs/2504.07070)，2025。综述大语言模型的个性化及多元偏好对齐方法。

## 作者与致谢

点击名片访问 GitHub 主页：

<p align="center">
  <a href="https://github.com/fluxaster"><img src="assets/author-card.svg" width="640" alt="fluxaster，偏好工程作者"></a>
</p>

- **[fluxaster](https://github.com/fluxaster)**：项目设计与开发维护。
- **开源协议**：本项目采用 [MIT License](LICENSE) 开源，作者头像不包含在授权范围内。
- 感谢 [linuxdo](https://linux.do/)社区的各位佬友的支持。
