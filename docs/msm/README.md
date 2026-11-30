# `pdb-md msm` 文档

`pdb-md msm` 把多条短 MD 轨迹构造成 Markov State Model（MSM）：特征化 → tICA → 聚类 → 计数/TPM → ITS/GMRQ/C-K 验证 → PCCA+ 宏观态 → TPT/MFPT → 报告。它同时提供 `pdb-md fes`，用于 metadynamics、重加权与 WHAM 后处理。

本目录的文档面向两类读者：

- **第一次使用者**：先读本页的安装、命令与流水线，再按 [`00-methodology.md`](00-methodology.md) 逐阶段理解参数。想动手时从 [`tutorial/README.md`](tutorial/README.md) 的六级阶梯开始。
- **要复现论文或审查方法的人**：直接看 [`01-thesis-evidence.md`](01-thesis-evidence.md) 的证据表与原文摘录，再用 [`02-reproduce.md`](02-reproduce.md) 的 `msm.yaml` 和 [`03-pitfalls.md`](03-pitfalls.md) 的排查表。

> 所有文档统一区分 **【论文原文】**（六篇 SJTU 学位论文的陈述与参数）与 **【本模块】**（`pdb-md` 的工程选择）。两者不能混用。

| 主题 | 【论文原文】 | 【本模块】 |
|---|---|---|
| 引擎 | MSMBuilder 3.8 / PyEMMA 2.5.7 | 默认 deeptime（可切 pyemma/msmbuilder） |
| 特征 | 原子对距离、接触、部分为笛卡尔坐标 | 距离/接触/二面角/RMSD，无坐标块 |
| GMRQ | MSMBuilder Rayleigh 商 | 留出测试 MSM 特征值之和的近似 |
| 宏观态数 | 结合自由能盆地人为确定 | 用户给定；`null` 时按特征值间隙估计 |

---

## 文档索引

| 文档 | 内容 |
|---|---|
| [`00-methodology.md`](00-methodology.md) | 逐步方法学：采样、特征化、tICA、聚类、MSM/TPM、ITS、GMRQ、C-K、PCCA+、TPT/MFPT、FES/增强采样；每步含目的、输入输出、论文取值、检查方法、原文引用、CLI 与产物 |
| [`01-thesis-evidence.md`](01-thesis-evidence.md) | 六篇论文的参数对照表（王灵燕、田佳琪、林梦娜、宋开元、郝志强、崔晓晨）与逐条原文摘录、章节锚点 |
| [`02-reproduce.md`](02-reproduce.md) | 逐篇完整 `msm.yaml`；论文工具链（MSMBuilder/PyEMMA）与本模块（deeptime）的逐项偏差 |
| [`03-pitfalls.md`](03-pitfalls.md) | 采样收敛、连通性、lag、GMRQ 过拟合、C-K 误差、宏观态数、重加权偏差、PBC、`mode: explicit`/`max_pairs` 等陷阱 |
| [`tutorial/README.md`](tutorial/README.md) | 上手路线：已知答案合成链 → 丙氨酸二肽 → 三后端对比；含三个可运行脚本 |

---

## 安装

```bash
pip install "pdb-md[msm]"
```

`msm` extra 会安装 `deeptime`、`mdtraj`、`matplotlib` 与 `PyYAML`。如需论文同款后端，可另外安装 MSMBuilder / PyEMMA，并在 `msm.yaml` 中设置 `engine.name` 与 `engine.python`；本模块只在运行时按需导入它们。

```bash
pdb-md msm doctor
```

`doctor` 会报告 `deeptime`、`mdtraj`、`matplotlib`、`pyemma`、`msmbuilder` 的可用性与版本；`deeptime` 与 `mdtraj` 是必需项。

---

## 快速开始

```bash
# 1. 写模板
pdb-md msm init --template -o msm.yaml

# 2. 编辑 input.topology / input.trajectories / features / 参数

# 3. 检查环境
pdb-md msm doctor

# 4. 只打印 RUN/SKIP 计划
pdb-md msm run msm.yaml --dry-run

# 5. 执行（可断点续跑）
pdb-md msm run msm.yaml --yes

# 6. 查看状态
pdb-md msm status .
```

单阶段执行或重跑：

```bash
pdb-md msm run msm.yaml --only featurize
pdb-md msm run msm.yaml --from cluster --to macro
pdb-md msm stage build msm.yaml
pdb-md msm report msm.yaml          # 等价于 msm stage report
```

---

## 流水线阶段

| 阶段 | 关键配置 | 主要产物 |
|---|---|---|
| `featurize` | `input`、`features` | `features/*.npy`、`manifest.json`、`time_meta.json` |
| `tica` | `decomposition.method/dim/lag_ns` | `tica/projection.npy`、`eigenvalues.npy`、`meta.json` |
| `cluster` | `cluster.method/n_microstates` | `cluster/dtrajs.npy`、`centers.npy`、`meta.json` |
| `build` | `msm.lag_ns/reversible/connectivity` | `msm/counts.npy`、`tpm.npy`、`its.csv`、`state_map.npy` |
| `validate` | `validate.*` | `validate/its_grid.csv`、`gmrq.csv`、`ck.csv`、`selection.json` |
| `macro` | `macro.method/n_macrostates` | `macro/memberships.npy`、`coarse_tpm.npy`、`stationary.npy` |
| `tpt` | `tpt.source/sink` | `tpt/fluxes.csv`、`pathways.json`、`mfpt.npy` |
| `report` | `report.formats/figures` | `report/report.md`、`report/*.png` |

固定顺序：`featurize → tica → cluster → build → validate → macro → tpt → report`。上游输入哈希不变时自动 SKIP；`--force` 强制重跑。`report.formats` 在 v1 只接受 `[md]`（Markdown 报告）；`html` 会被配置校验拒绝，matplotlib 缺失时仍会写 `report.md` 并跳过 PNG。

---

## 最小 `msm.yaml`

```yaml
schema_version: 1
run_name: my_msm
workdir: .
seed: 0
input:
  topology: 02_topology/conf.gro
  trajectories: ["07_pbc/rep*/*_5center.xtc"]
  pbc_state: corrected
  stride: 10
features:
  - name: protein_dna_min
    kind: distances
    mode: min
    selections:
      - {name: protein_ca, selection: "protein and name CA"}
      - {name: nucleic_c1, selection: "nucleic and name C1'"}
    pairs: [[protein_ca, nucleic_c1]]
decomposition:
  method: tica
  dim: 4
  lag_ns: 20.0
cluster:
  method: kcenters
  n_microstates: 500
msm:
  lag_ns: 20.0
```

完整模板见 [`pdb_md/msm/templates/msm.yaml`](../../pdb_md/msm/templates/msm.yaml)。

---

## `pdb-md fes`（增强采样后处理）

```bash
# 普通 metadynamics：写偏置面（v1 只接受 PLUMED HILLS，不接受 COLVAR）
pdb-md fes metad --hills HILLS --out fes/ --temp 310

# WT-MetaD：额外写 F = -V·γ/(γ-1)
pdb-md fes metad --hills HILLS --out fes/ --temp 310 --bias-factor 20

# 偏置 COLVAR 重加权（报告 ESS）
pdb-md fes reweight --colvar COLVAR --bias-col bias --out rw/ --temp 310

# umbrella sampling WHAM（调用 gmx wham）
pdb-md fes wham --windows windows/ --out wham/
```

方法学与公式说明见 [`00-methodology.md`](00-methodology.md) 第 11 节；常见错误见 [`03-pitfalls.md`](03-pitfalls.md)。

`fes metad` 在 v1 只解析 PLUMED `HILLS` 文件，**不接受 `--colvar`**；带偏置列的 `COLVAR` 请走 `fes reweight`。

---

## 依赖与许可证

- **核心 `pdb-md`**：BSD-3-Clause（见仓库根目录 `LICENSE`）。
- **deeptime**（LGPL-3.0）与 **mdtraj**（LGPL-2.1）：`msm` extra 的可选运行时依赖，本仓库**不 vendored、不复制其源码**；不安装时核心功能不受影响，`pdb-md msm` 会给出安装提示。
- **PyEMMA**（LGPL-3.0）与 **MSMBuilder**（LGPL-2.1+）：可选的论文工具链后端，只在使用 `engine.name: pyemma` / `msmbuilder` 时按需导入，同样不随本仓库分发。

---

## 数据与引用

- 六篇论文的全文位于 `/data2/SJTU_THESIS_SAVE/MD_Simulation/`；`01-thesis-evidence.md` 给出完整文件名、章节锚点与逐字摘录。
- 论文参数只是“在该体系上被验证过的一组值”，不是本模块默认值；换体系必须重做 ITS/GMRQ/C-K/收敛性检查。

```bibtex
@software{pdb_md_msm,
  title  = {pdb-md: MSM module},
  author = {PDB-MD-Suite contributors},
  url    = {https://github.com/MaybeBio/PDB-MD-Suite}
}
```
