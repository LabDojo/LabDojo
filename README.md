<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/labdojo-lockup-light.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/labdojo-lockup.png">
    <img alt="LabDojo" src="assets/labdojo-lockup.png" width="360">
  </picture>
</p>

<h3 align="center">Foundry-scale wet lab simulation for AI agent training and evaluation</h3>
<p align="center">面向 AI 智能体训练与评测的工厂级湿实验仿真平台</p>

<p align="center">
  <a href="https://labdojo.github.io/"><img src="https://img.shields.io/badge/Website-labdojo.github.io-2658b8?style=flat-square" alt="Website"></a>
  <a href="https://labdojo.github.io/replays.html"><img src="https://img.shields.io/badge/3D_Replays-Interactive_Demo-0d7a6d?style=flat-square" alt="Interactive Replays"></a>
  <a href="https://labdojo.github.io/docs/"><img src="https://img.shields.io/badge/Docs-EN_%2F_%E4%B8%AD%E6%96%87-334155?style=flat-square" alt="Documentation"></a>
  <img src="https://img.shields.io/badge/Technical_Report-Coming_Soon-b45309?style=flat-square" alt="Technical Report Coming Soon">
  <img src="https://img.shields.io/badge/Code-Coming_Soon-64748b?style=flat-square" alt="Code Coming Soon">
</p>

[![LabDojo instrument wall with individual instruments, robotic workcells and automated lines](assets/screenshots/instrument-wall.png)](https://labdojo.github.io/)

> [!NOTE]
> The **technical report** and **open-source code** are coming soon.
> Watch this repository for release updates. The [interactive demos](https://labdojo.github.io/#replay-entries) and [documentation](https://labdojo.github.io/docs/) are available now.

## News

- **December 14, 2026** · Released the [LabDojo public preview](https://labdojo.github.io/) with a 3D instrument catalog, automated workcells, and developer documentation in English and Chinese.

## Overview

**LabDojo** provides foundry-scale wet lab simulation for AI agent training and evaluation. Agents operate virtual instruments and robotic transport systems through CLI and MCP commands. They use instrument readings and fault reports to adjust their plans as the simulation clock advances.

Unlike stateless tool-calling benchmarks, LabDojo tracks physical samples continuously across instruments on a unified `LabWorld` kernel. Every action is logged into a canonical transcript and deterministically replayed by an independent evaluator, keeping agent-visible observations strictly separated from hidden physical ground truth.

### At a Glance

| Dimension | Public Scope |
| --- | --- |
| **Lab Assets** | **98** instruments and transport platforms across analytical, protein, liquid handling, plate processing, nucleic acid, cell assay, and robotic automation |
| **Sample Components** | **326** modeled sample components with composition dynamics and well-level provenance lineage |
| **Instrument Actions** | **554** registered `official_ops` CLI actions across **83** instruments with vendor-grounded procedures |
| **Workcells & Lines** | **12** 3D workcells and biofoundry lines, from single screening cells to the four-zone **Foundry One** planar-maglev hall |

## Key Capabilities

- **Unified `LabWorld` Kernel & Shared Simulation Clock:** Instruments, liquid handlers, rail-mounted arms, and planar-maglev movers act on the same physical containers along a synchronized clock.
- **End-to-End Sample Tracking & Provenance Lineage:** Tracks liquid volumes, component concentrations, physical state changes, and well-level ancestry across pipetting, shaking, centrifugation, sealing/peeling, thermal control, imaging, and optical reads.
- **Physics-Grounded Modeling, Faults & 3D Workcells:** Supports calibration and interlock procedures (`official_ops`), fault injection and recovery workflows, and articulated 3D workcell visualization.
- **Structured CLI / MCP Control & Deterministic Replay:** Provides a 17-command Unix CLI (with optional MCP bridge), strict public/evaluator visibility isolation, and byte-for-byte replay verification.

## Explore LabDojo

[![Sample explorer showing DNA integrity and eight categories of sample components](assets/screenshots/samples.png)](https://labdojo.github.io/?lang=en#samples)

[Explore sample dynamics](https://labdojo.github.io/?lang=en#samples) to see how two samples can contain the same amount of DNA yet differ in integrity.

| [Automation lines and workcells](https://labdojo.github.io/?lang=en#architecture) | [Two-plate scheduling](https://labdojo.github.io/replays.html?lang=en#replay=tab=schedule_two_plates&view=occupancy&step=16) |
| --- | --- |
| [![Gallery of 3D workcells and automation lines](assets/screenshots/workcells.png)](https://labdojo.github.io/?lang=en#architecture) | [![Step 16 of the two-plate replay with the instrument occupancy timeline](assets/screenshots/scheduling.png)](https://labdojo.github.io/replays.html?lang=en#replay=tab=schedule_two_plates&view=occupancy&step=16) |

[![Foundry One replay at step 136 with the four-zone hall, plate readings and the recorded command trace](assets/screenshots/foundry-one.png)](https://labdojo.github.io/replays.html?lang=en#replay=tab=foundry_optics&step=136)

**Foundry One** groups six work islands into four functional zones. The color inspection replay uses islands B1 and D1. [Open step 136 of 179](https://labdojo.github.io/replays.html?lang=en#replay=tab=foundry_optics&step=136) to see the readings for plate P6 alongside the agent’s decision. Select **Hall Panorama** to see the entire workcell.

### Project links

- **Project Website:** [https://labdojo.github.io/](https://labdojo.github.io/)
- **Interactive 3D Replays:** [https://labdojo.github.io/replays.html](https://labdojo.github.io/replays.html)
  - Closed-loop serial dilution
  - Two-plate multi-device scheduling
  - Multi-device fault detection and recovery
  - Wide-range absorbance and fluorescence quantification
  - Foundry One colour QC on work islands B1 and D1
- **Documentation:** [English Developer Wiki](https://labdojo.github.io/docs/) | [中文开发者文档](https://labdojo.github.io/docs/zh/)

## Release Roadmap

- [x] Public website, 98-asset instrument catalog, interactive 3D replays, and bilingual developer wiki
- [ ] **Technical Report** (Coming Soon)
- [ ] **Open-Source Code Release** (Coming Soon)
