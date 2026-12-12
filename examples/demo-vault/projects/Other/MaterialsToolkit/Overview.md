---
title: MaterialsToolkit
aliases: [Materials toolkit overview, 材料工具总览]
type: toolkit
updated: 2026-06-18
tags: [projects/tools, demo]
---

# MaterialsToolkit

## 用途 · Purpose

Summarize measurements and report how many readings support each mean.

## 当前进展 · Current status

On 2026-06-18 the fictional routine began reporting valid counts alongside means. [[projects/Other/MaterialsToolkit/logs/2026-06-18|Change record]].

## 处理规则 · Approach and key decisions

Keep a measured zero in the denominator. Exclude a missing reading from both the sum and count. The [[projects/Research/BatteryResearch/Overview|study]] owns the decision about sample sufficiency.

### Example

| Input | Mean | Valid | Total |
| --- | ---: | ---: | ---: |
| 92, 94, missing | 93 | 2 | 3 |
| 0, 94, missing | 47 | 2 | 3 |

## 重要资料入口 · Evidence and files

[[projects/Research/BatteryResearch/Data|Example input]] · [[projects/README|Project index]]
