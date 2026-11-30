# 复现指南：把论文参数写成 `msm.yaml`

本文件把 [`01-thesis-evidence.md`](01-thesis-evidence.md) 中的参数逐篇映射为**完整的 `msm.yaml`**，并列出论文工具链（MSMBuilder 3.8 / PyEMMA 2.5.7）与本模块（默认 deeptime）之间的偏差。

> **重要前提**
>
> 1. 下面的 `features.selections` 是**结构选择骨架**：论文给出的是残基清单/原子对数，具体 `resid`、`chainid`、`resname` 必须按你的拓扑核对。mdtraj selection 写错会直接报“selected no atoms”。
> 2. 论文的精确距离对数（如 2006、3888、2592）由拓扑上的原子数决定；本模块按 selection 展开，**不保证展开后恰好等于论文对数**。若要逐对复现，请用 `mode: explicit` 并把论文的原子索引对写成列表（见 [`03-pitfalls.md`](03-pitfalls.md)）。
> 3. `engine.name` 可以写 `msmbuilder` / `pyemma` 以贴近论文工具链；这些后端需要额外安装，并通过 `engine.python` 指定解释器。默认 `deeptime` 不需要这些包。
> 4. 所有相对路径相对于 `msm.yaml` 所在目录（`workdir: .`）。

---

## 0. 公共运行方式

```bash
# 任选一个 YAML 保存为 msm.yaml
pdb-md msm doctor
pdb-md msm run msm.yaml --dry-run
pdb-md msm run msm.yaml --yes
pdb-md msm status .
```

若只想复现某个阶段：

```bash
pdb-md msm run msm.yaml --only featurize
pdb-md msm run msm.yaml --from cluster --to macro
```

---

## 1. 王灵燕 2022（AAG / HOXD9，`#3.2.4`）

论文参数：2006 个距离对（dp1）、4 个 tIC、tICA lag 20 ns、K-centers 500 微态、MSM lag 20 ns、PCCA+ 7 宏观态、GMRQ 50 折 1:1、C-K k=1–4。

```yaml
schema_version: 1
run_name: wang2022_aag
workdir: .
seed: 0

system:
  temperature_K: 310.0

engine:
  name: msmbuilder          # 论文使用 MSMBuilder 3.8；也可改 deeptime
  python: null

input:
  topology: 02_topology/conf.gro
  trajectories: ["07_pbc/rep*/*_5center.xtc"]
  pbc_state: corrected
  stride: 10
  time_unit: auto
  dt_ps: null
  start_ns: null
  end_ns: null

features:
  - name: dp1
    kind: distances
    mode: all
    max_pairs: 20000
    selections:
      - {name: lesion,      selection: "resname 3MA and not name H*"}
      - {name: e125_141,    selection: "resid 125 to 141 and name CA"}
      - {name: insert,      selection: "resid 155 to 169 and not name H*"}
      - {name: i170_183,    selection: "resid 170 to 183 and name CA"}
      - {name: l200_204,    selection: "resid 200 to 204 and name CA"}
      - {name: s216_219,    selection: "resid 216 to 219 and name CA"}
      - {name: a260_275,    selection: "resid 260 to 275 and name CA"}
      - {name: y127_h136_y159_n169, selection: "(resid 127 or resid 136 or resid 159 or resid 169) and not name H*"}
      - {name: y162,        selection: "resid 162 and not name H*"}
      - {name: dna_bases,   selection: "resname DA DC DG DT and not name H*"}
    pairs:
      - [lesion, e125_141]
      - [lesion, insert]
      - [lesion, i170_183]
      - [lesion, l200_204]
      - [lesion, s216_219]
      - [lesion, a260_275]
      - [lesion, y127_h136_y159_n169]
      - [lesion, dna_bases]
      - [y162, a260_275]
      - [y162, dna_bases]

decomposition:
  method: tica
  dim: 4
  lag_ns: 20.0

cluster:
  method: kcenters
  n_microstates: 500

msm:
  lag_ns: 20.0
  reversible: true
  connectivity: largest

validate:
  lag_grid_ns: [10, 20, 30, 40]
  dim_grid: [2, 3, 4, 5]
  microstate_grid: [100, 200, 300, 400, 500, 600, 700, 800]
  gmrq_folds: 50
  gmrq_train_fraction: 0.5
  gmrq_score_dim: 3
  ck_lags: [1, 2, 3, 4]
  bootstrap: 100

macro:
  method: pcca+
  n_macrostates: 7

tpt:
  source: 0
  sink: 6

report:
  formats: [md]
  figures: [its, gmrq, ck, tica_projection, fes, network, flux, populations, mfpt]
```

HOXD9 体系（`#5.2.4`）把 `run_name` 改掉、特征换成第 5 章的 dp1–dp7 距离对、`n_macrostates: 10`，其余结构相同；论文 `#5.2.4` 明确写道“设置tICA相关滞后时间为20ns，tICs成分数为4，微观态个数为500”，因此 HOXD9 的 `decomposition.lag_ns` 应为 20 ns。第 5 章另有 300 条 × 100 ns（累计 30 µs）、tICA lag 20 ns 的最终模型。

---

## 2. 田佳琪 2021（ppGalNAc-T2，`#3.2.4`）

论文参数：dp1 距离对、4 个 tIC、tICA lag 20 ns、K-centers 500、MSM lag 20 ns、PCCA+ 5 宏观态。

```yaml
schema_version: 1
run_name: tian2021_t2
workdir: .
seed: 0

system:
  temperature_K: 310.0

engine:
  name: msmbuilder
  python: null

input:
  topology: 02_topology/conf.gro
  trajectories: ["07_pbc/rep*/*_5center.xtc"]
  pbc_state: corrected
  stride: 10
  time_unit: auto
  dt_ps: null
  start_ns: null
  end_ns: null

features:
  - name: dp1
    kind: distances
    mode: all
    max_pairs: 50000
    selections:
      - {name: udp,        selection: "resname UDP and not name H*"}
      - {name: mn,         selection: "resname MN and not name H*"}
      - {name: catalytic,  selection: "resid 360 to 380 and not name H*"}
      - {name: motif,      selection: "resid 325 to 340 and not name H*"}
      - {name: acceptor,   selection: "not name H* and not resname HOH"}
    pairs:
      - [udp, catalytic]
      - [udp, motif]
      - [mn, catalytic]
      - [acceptor, catalytic]

decomposition:
  method: tica
  dim: 4
  lag_ns: 20.0

cluster:
  method: kcenters
  n_microstates: 500

msm:
  lag_ns: 20.0
  reversible: true
  connectivity: largest

validate:
  lag_grid_ns: [10, 20, 30, 40]
  dim_grid: [2, 3, 4, 5]
  microstate_grid: [500, 600, 700, 800]
  gmrq_folds: 50
  gmrq_train_fraction: 0.5
  gmrq_score_dim: 3
  ck_lags: [1, 2, 3, 4]
  bootstrap: 100

macro:
  method: pcca+
  n_macrostates: 5

report:
  formats: [md]
  figures: [its, gmrq, ck, tica_projection, fes, network, populations, mfpt]
```

TDG 变体（`#4.2.4`）：`run_name: tian2021_tdg`，`n_macrostates: 9`，`msm.lag_ns: 30.0`，`features` 换成 TDG 的 dp1（1314 个距离对，含 K232–F243 等基序）。

---

## 3. 林梦娜 2021（MHC-I，`#2.1.3` / `#2.1.4`）

论文参数：3888 个距离对、4 个 tIC、K-centers 500、PCCA+ 4 宏观态、MSM lag 20 ns、C-K + ITS 网格（10/20/30 ns × 500–800）。

```yaml
schema_version: 1
run_name: lin2021_mhci
workdir: .
seed: 0

system:
  temperature_K: 310.0

engine:
  name: msmbuilder
  python: null

input:
  topology: 02_topology/conf.gro
  trajectories: ["07_pbc/rep*/*_5center.xtc"]
  pbc_state: corrected
  stride: 10
  time_unit: auto
  dt_ps: null
  start_ns: null
  end_ns: null

features:
  - name: dp3888
    kind: distances
    mode: all
    max_pairs: 10000
    selections:
      - {name: peptide_ca, selection: "chainid 0 and name CA"}
      - {name: helix_a1,   selection: "chainid 1 and resid 58 to 84 and name CA"}
      - {name: helix_a2,   selection: "chainid 1 and resid 139 to 171 and name CA"}
      - {name: beta_sheet, selection: "chainid 1 and (resid 6 to 10 or resid 23 to 27 or resid 33 to 35 or resid 96 to 100 or resid 114 to 117 or resid 122 to 124) and name CA"}
      - {name: peptide_heavy, selection: "chainid 0 and not name H*"}
      - {name: groove_sidechain, selection: "chainid 1 and (resid 7 or resid 63 or resid 66 or resid 77 or resid 84 or resid 143 or resid 146 or resid 147 or resid 159 or resid 171) and not name H*"}
    pairs:
      - [peptide_ca, helix_a1]
      - [peptide_ca, helix_a2]
      - [peptide_ca, beta_sheet]
      - [peptide_heavy, groove_sidechain]

decomposition:
  method: tica
  dim: 4
  lag_ns: 20.0

cluster:
  method: kcenters
  n_microstates: 500

msm:
  lag_ns: 20.0
  reversible: true
  connectivity: largest

validate:
  lag_grid_ns: [10, 20, 30]
  dim_grid: [2, 3, 4]
  microstate_grid: [500, 600, 700, 800]
  gmrq_folds: 50
  gmrq_train_fraction: 0.5
  gmrq_score_dim: 3
  ck_lags: [1, 2, 3, 4]
  bootstrap: 100

macro:
  method: pcca+
  n_macrostates: 4

tpt:
  source: 0
  sink: 3

report:
  formats: [md]
  figures: [its, gmrq, ck, tica_projection, fes, network, flux, populations, mfpt]
```

gp41 变体（`#3.1.3`）：`run_name: lin2021_gp41`，特征改为 2592 个 NHR（Ala533–Leu568）主链 Cα 对，`n_macrostates: 6`，`tpt.sink: 5`。

---

## 4. 宋开元 2023（MHC-II / HLA-DR1，`#3.1.6`）

论文参数：四组距离 1200 + 1152 + 807 + 13、4 个 tIC、tICA lag 20 ns、K-centers 500、MSM lag 20 ns、PCCA+ 6 宏观态、C-K + 截短。

```yaml
schema_version: 1
run_name: song2023_mhcii
workdir: .
seed: 0

system:
  temperature_K: 310.0

engine:
  name: msmbuilder
  python: null

input:
  topology: 02_topology/conf.gro
  trajectories: ["07_pbc/rep*/*_5center.xtc"]
  pbc_state: corrected
  stride: 10
  time_unit: auto
  dt_ps: null
  start_ns: null
  end_ns: null

features:
  - name: g1_peptide_ca_vs_groove_ca
    kind: distances
    mode: all
    max_pairs: 5000
    selections:
      - {name: peptide_ca, selection: "chainid 0 and name CA"}
      - {name: groove_ca, selection: "chainid 1 and (resid 9 10 23 24 31 32 or resid 10 11 30 31 35 36 or resid 46 to 77 or resid 52 to 87) and name CA"}
    pairs: [[peptide_ca, groove_ca]]
  - name: g2_alpha1_vs_beta1_ca
    kind: distances
    mode: all
    max_pairs: 5000
    selections:
      - {name: alpha1_ca, selection: "chainid 1 and resid 46 to 77 and name CA"}
      - {name: beta1_ca,  selection: "chainid 2 and resid 52 to 87 and name CA"}
    pairs: [[alpha1_ca, beta1_ca]]
  - name: g3_peptide_sidechain_vs_groove_sidechain
    kind: distances
    mode: all
    max_pairs: 5000
    selections:
      - {name: peptide_sc, selection: "chainid 0 and (resid 4 6 7 8 9 10 12) and not name H*"}
      - {name: groove_sc,  selection: "chainid 1 and (resid 11 22 24 31 32 34 43 54 62 73) and not name H*"}
    pairs: [[peptide_sc, groove_sc]]
  - name: g4_key_hbonds
    kind: distances
    mode: explicit
    max_pairs: 100
    pairs: [[0, 1]]

decomposition:
  method: tica
  dim: 4
  lag_ns: 20.0

cluster:
  method: kcenters
  n_microstates: 500

msm:
  lag_ns: 20.0
  reversible: true
  connectivity: largest

validate:
  lag_grid_ns: [10, 20, 30, 40]
  dim_grid: [2, 3, 4, 5]
  microstate_grid: [500, 600, 700, 800]
  gmrq_folds: 50
  gmrq_train_fraction: 0.5
  gmrq_score_dim: 3
  ck_lags: [1, 2, 3, 4]
  bootstrap: 100

macro:
  method: pcca+
  n_macrostates: 6

tpt:
  source: 0
  sink: 5

report:
  formats: [md]
  figures: [its, gmrq, ck, tica_projection, fes, network, flux, populations, mfpt]
```

组 4 的 13 个氢键重原子对必须按论文图 3-4 的具体原子替换 `[[0, 1]]` 占位；`mode: explicit` 要求两端各解析为一个原子。

---

## 5. 郝志强 2024（ApNGT / UDP-Glc，`#4.2.3` / `#4.2.5`）

论文参数：配体–蛋白接触（重原子，8 Å）、前 2 个 tIC、k-means 600、MSM lag 15 ns、PCCA++ 6 宏观态、ITS + C-K、PyEMMA 2.5.7。

```yaml
schema_version: 1
run_name: hao2024_apngt
workdir: .
seed: 0

system:
  temperature_K: 310.0

engine:
  name: pyemma             # 论文明确使用 PyEMMA 2.5.7
  python: null

input:
  topology: 02_topology/conf.gro
  trajectories: ["07_pbc/rep*/*_5center.xtc"]
  pbc_state: corrected
  stride: 10
  time_unit: auto
  dt_ps: null
  start_ns: null
  end_ns: null

features:
  - name: ligand_contacts
    kind: contacts
    cutoff_nm: 0.8          # 8 Å
    scheme: closest-heavy
    selections:
      - {name: ligand,  selection: "resname UDP and not name H*"}
      - {name: protein, selection: "protein and not name H*"}
    pairs: [[ligand, protein]]

decomposition:
  method: tica
  dim: 2                    # 最终 MSM 用前 2 个 tIC
  lag_ns: 15.0             # 原文未给 tICA lag；此处取 MSM lag 作可运行占位，必须重扫

cluster:
  method: kmeans
  n_microstates: 600

msm:
  lag_ns: 15.0
  reversible: true
  connectivity: largest

validate:
  lag_grid_ns: [10, 15, 20, 25]
  dim_grid: [2, 3, 4]
  microstate_grid: [400, 500, 600, 700]
  gmrq_folds: 50
  gmrq_train_fraction: 0.5
  gmrq_score_dim: 3
  ck_lags: [1, 2, 3, 4]
  bootstrap: 100

macro:
  method: pcca+
  n_macrostates: 6

tpt:
  source: 0
  sink: 5

report:
  formats: [md]
  figures: [its, ck, tica_projection, fes, network, flux, populations, mfpt]
```

3 态对照模型：复制该文件，改 `run_name: hao2024_apngt_3state`、`macro.n_macrostates: 3`、`tpt.sink: 2`。

---

## 6. 崔晓晨 2024（胰岛素单体，`#4.2.4`）

论文参数：重原子 N/Cα/C/O/Cβ、tICA lag 5 ns、K-centers、野生型 100 微态 / 突变型 50、MSM lag 5 ns、PCCA+ 4 / 3 宏观态、GMRQ 50 折。

> **偏差提示**：论文用 MSMBuilder 的 `DRIDFeaturizer` 提取重原子笛卡尔坐标；本模块没有坐标特征块。下面的 YAML 用重原子距离对近似，**不能逐字复现论文特征**。若必须复现坐标特征，需要扩展 `features` 模块或先在外部生成特征矩阵。

```yaml
schema_version: 1
run_name: cui2024_insulin_wt
workdir: .
seed: 0

system:
  temperature_K: 298.0

engine:
  name: msmbuilder
  python: null

input:
  topology: 02_topology/conf.gro
  trajectories: ["07_pbc/rep*/*_5center.xtc"]
  pbc_state: corrected
  stride: 10
  time_unit: auto
  dt_ps: null
  start_ns: null
  end_ns: null

features:
  - name: heavy_atom_distances
    kind: distances
    mode: all
    max_pairs: 20000
    selections:
      - {name: chain_a, selection: "chainid 0 and name N CA C O CB"}
      - {name: chain_b, selection: "chainid 1 and name N CA C O CB"}
    pairs: [[chain_a, chain_b]]

decomposition:
  method: tica
  dim: 2
  lag_ns: 5.0

cluster:
  method: kcenters
  n_microstates: 100

msm:
  lag_ns: 5.0
  reversible: true
  connectivity: largest

validate:
  lag_grid_ns: [5, 10, 15]
  dim_grid: [2, 3]
  microstate_grid: [50, 100, 200, 300]
  gmrq_folds: 50
  gmrq_train_fraction: 0.5
  gmrq_score_dim: 3
  ck_lags: [1, 2, 3]
  bootstrap: 100

macro:
  method: pcca+
  n_macrostates: 4

tpt:
  source: 0
  sink: 2

report:
  formats: [md]
  figures: [its, gmrq, ck, tica_projection, fes, network, flux, populations, mfpt]
```

突变型变体：`run_name: cui2024_insulin_mut`，`cluster.n_microstates: 50`，`validate.microstate_grid: [50, 100, 200, 300, 400]`，`macro.n_macrostates: 3`，`tpt.sink: 2`。

---

## 7. 论文工具链 vs 本模块：逐项偏差

| 环节 | 论文（MSMBuilder 3.8 / PyEMMA 2.5.7） | 本模块（默认 deeptime） | 对复现的影响 |
|---|---|---|---|
| 特征 | MSMBuilder featurizer：距离、接触、重原子坐标（DRIDFeaturizer） | `distances` / `contacts` / `dihedrals` / `rmsd`，**无笛卡尔坐标块** | 崔晓晨的坐标特征不能逐字复现；其余可近似 |
| tICA | MSMBuilder/PyEMMA tICA；lag 以帧或 ns 指定 | deeptime tICA；`decomposition.lag_ns` 换算为帧 | 数值实现不同，投影符号/尺度可能不同；ITS 应一致 |
| 聚类 | MSMBuilder K-centers：随机/种子首中心，近似最远点 | 仓库内**确定性**贪心 K-centers：首中心取离均值最近点，平局取最小索引 | 微态边界与论文不完全相同；结果对首中心不敏感但非逐点一致 |
| MSM 估计 | MSMBuilder/PyEMMA 最大似然 + 可逆性 | deeptime `MaximumLikelihoodMSM`，`reversible: true` | 数值接近，但计数/连通处理不同 |
| 连通性 | 论文通常不显式裁剪，PCCA 在全状态上做 | `connectivity: largest` 裁掉有向强连通集外的状态 | 被裁状态的帧不参与建模；论文可能保留 |
| ITS | 自建 / MSMBuilder | `build/its.csv` + `validate/its_grid.csv` | 定义一致；网格与列名不同 |
| GMRQ | MSMBuilder 的 Rayleigh 商交叉验证 | **再实现的近似**：留出测试 MSM 前 `score_dim` 个特征值之和（含 1） | 分数不可与论文逐项比较，只能做相对排序 |
| C-K | MSMBuilder/PyEMMA 的 C-K | deeptime 预测/估计 + 按轨迹 bootstrap | 置信区间构造不同 |
| PCCA+ | MSMBuilder PCCA+ / PyEMMA PCCA++ | deeptime PCCA+；`n_macrostates` 用户给定 | 宏观态边界可能不同；数量需人工判断 |
| TPT/MFPT | MSMBuilder/PyEMMA | deeptime `transition_path_theory` / MFPT | 路径枚举与排序可能不同；单位是 lag 倍数 |
| FES | PLUMED `sum_hills` / 重加权 / `gmx wham` | `pdb-md fes metad/reweight/wham`；WT-MetaD 用 `F = -V·γ/(γ-1)` | 普通 MetaD 与论文一致；WT 关系是本模块的修正实现 |
| 软件版本 | MSMBuilder 3.8、PyEMMA 2.5.7、GROMACS 2019/2019.2 | deeptime（版本由 `pdb-md msm doctor` 报告） | 论文表格不能直接当成本模块的版本声明 |

### 7.1 无法通过 YAML 消除的偏差

1. **精确原子对集合**：论文列出的残基/原子清单需要在拓扑上逐一核对；`mode: all` 的展开结果依赖拓扑原子数。
2. **随机性**：论文的 K-centers 可能带随机首中心；本模块是确定性的。若论文结果依赖某次随机初始化，无法逐位复现。
3. **GMRQ 估计器**：本模块是近似实现，不能用来复核论文的具体分数。
4. **PCCA 变体**：论文有 PCCA+ 与 PCCA++；本模块只有 PCCA+。
5. **坐标特征**：崔晓晨的 DRIDFeaturizer 坐标特征无对应块。

### 7.2 建议的复现顺序

1. 先只跑 `featurize`，核对特征数与论文对数、检查 `NaN`/方差。
2. 用 `validate` 的 ITS 网格复选 tICA lag 与微态数，不要直接照搬论文值。
3. 用 GMRQ 相对排序选超参数，再用 C-K 确认马尔可夫性。
4. 最后才跑 `macro` / `tpt`，并人工核对宏观态数与源/汇定义。
