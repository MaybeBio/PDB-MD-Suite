# MSM 方法学：从轨迹到动力学模型

本文件是 `pdb-md msm` / `pdb-md fes` 的方法学主文档，按流水线顺序解释每一步**做什么、输入输出是什么、关键参数如何取、如何检查、论文原文怎么说，以及本模块用什么命令和产物实现**。

阅读约定（全文统一）：

- **【论文原文】**：来自六篇上海交通大学学位论文的陈述或参数取值，只做转述与摘录，不代表本模块的实现。
- **【本模块】**：`pdb-md` 当前代码的工程选择，可能与论文工具链（MSMBuilder 3.8 / PyEMMA 2.5.7 / GROMACS 2019）不同。
- 引文格式为 `论文标识#章节号`，例如 `王灵燕#3.2.4`。论文标识与完整文件名、可引用的原文摘录见 [`01-thesis-evidence.md`](01-thesis-evidence.md)。
- 参数取值若只出现在论文中，会明确标注为论文取值；本模块的默认值来自 [`pdb_md/msm/templates/msm.yaml`](../../pdb_md/msm/templates/msm.yaml)，不要混用。

> **一句话原则**：论文给出的是“在某个体系上被验证过的一组参数”，不是通用默认值。把论文参数搬到一个新体系时，必须重新做 ITS / GMRQ / C-K / 收敛性检查。

---

## 0. 流水线与产物总览

`pdb-md msm` 的固定阶段顺序是：

```
featurize → tica → cluster → build → validate → macro → tpt → report
```

其中 `tpt` 只有在 `msm.yaml` 写了 `tpt.source` / `tpt.sink` 时才启用。`tpt` 启用时 `macro.n_macrostates` 必须有值；省略整个 `macro:` 段会采用默认值 7（这是合法配置），只有显式写 `n_macrostates: null` 才会被拒绝。

| 阶段 | 目的 | 主要产物（相对 `workdir`） | 单阶段命令 |
|---|---|---|---|
| 采样（模块外） | 产生多条短轨迹 | `07_pbc/repN/*_5center.xtc` | `pdb-md md run run.yaml --yes` |
| `featurize` | 轨迹 → 特征矩阵 | `features/<block>.npy`、`features/manifest.json`、`features/time_meta.json` | `pdb-md msm stage featurize msm.yaml` |
| `tica` | 特征 → 慢变量投影 | `tica/projection.npy`、`tica/eigenvalues.npy`、`tica/meta.json` | `pdb-md msm stage tica msm.yaml` |
| `cluster` | 投影 → 微态标签 | `cluster/dtrajs.npy`、`cluster/centers.npy`、`cluster/meta.json` | `pdb-md msm stage cluster msm.yaml` |
| `build` | 计数、TPM、ITS 曲线 | `msm/counts.npy`、`msm/tpm.npy`、`msm/eigenvalues.npy`、`msm/its.csv`、`msm/state_map.npy`、`msm/centers.npy`、`msm/meta.json` | `pdb-md msm stage build msm.yaml` |
| `validate` | ITS 网格、GMRQ、C-K | `validate/its_grid.csv`、`validate/gmrq.csv`、`validate/selection.json`、`validate/ck.csv` | `pdb-md msm stage validate msm.yaml` |
| `macro` | PCCA+ 粗粒化 | `macro/memberships.npy`、`macro/coarse_tpm.npy`、`macro/stationary.npy`、`macro/meta.json` | `pdb-md msm stage macro msm.yaml` |
| `tpt` | 通量、路径、MFPT | `tpt/fluxes.csv`、`tpt/pathways.json`、`tpt/mfpt.npy`、`tpt/meta.json` | `pdb-md msm stage tpt msm.yaml` |
| `report` | 汇总报告与图 | `report/report.md`、`report/*.png` | `pdb-md msm stage report msm.yaml` |

一次完整运行：

```bash
pdb-md msm init --template -o msm.yaml     # 写模板
pdb-md msm doctor                          # 检查 deeptime/mdtraj 等引擎
pdb-md msm run msm.yaml --dry-run          # 只打印 RUN/SKIP 计划
pdb-md msm run msm.yaml --yes              # 真正执行
pdb-md msm status .                        # 查看 state.json
```

每个阶段都做输入哈希；上游不变时自动 SKIP，`--force` 或 `--only` 可强制重跑。运行状态写在 `state.json`，日志写在 `logs/`。

---

## 1. 采样（sampling）

### 目的

用多条**相互独立或弱相关**的短轨迹覆盖构象空间，使后续 MSM 的转移计数在每个微态之间有足够的统计量。MSM 不要求单条轨迹跨越整个慢过程，而要求轨迹集合整体覆盖慢过程的各个盆地与连接区域。

### 输入 / 输出（文件与格式）

- 输入：初始结构（PDB/GRO）、拓扑（GRO/PDB/PSF/PRMTOP/H5）、MD 参数（`.mdp`）。
- 输出：生产轨迹 `*.xtc`（推荐先经过 `pdb-md md pbc` 的 `_5center.xtc`）、对应拓扑。
- `msm.yaml` 中通过 `input.topology` 与 `input.trajectories`（glob 列表）引用；`input.pbc_state` 记录是否已做 PBC 校正。

### 关键参数与论文取值

- **论文原文**：王灵燕 AAG 体系使用 240 条 × 100 ns = 24 µs；HOXD9 体系约 30 µs。宋开元使用 200 条 × 100 ns = 20 µs。田佳琪使用 199/252 条 × 100 ns（不同章节分别为约 20–25 µs）。林梦娜 MHC-I 为 241 条 × 100 ns = 24.1 µs，gp41 为 238 条 × 100 ns（合计约 23.8 µs）。郝志强为 140 条 × 100 ns = 14 µs。崔晓晨为 70 条 × 50 ns = 3.5 µs（每个体系）。
- **论文原文**：采样前常用 SMD/TMD/REMD 等增强采样生成初始路径，再沿路径做无偏 MD；若发现覆盖不足，可做自适应采样。宋开元 `#2.2.2.1` 明确写道“在构建过程中若发现某些构象变化过程采样不充分，也可有针对性地进适应性采样（adaptive sampling）”。
- **本模块**：`pdb-md msm` **不执行 MD，也不实现自适应采样闭环**。它只消费已有的轨迹集合。自适应采样需要在模块外完成（例如用 `pdb-md md` 产生新一轮轨迹），再把新轨迹加入 `input.trajectories` 后重跑。

### 检查方法

1. 每条轨迹的帧数、时间步长、总时长是否一致（`features/time_meta.json` 会记录）。
2. 轨迹是否已做 PBC 校正（见 [`03-pitfalls.md`](03-pitfalls.md) 第 8 节）。
3. 累计采样是否收敛：见 §6、§7、§8 的 ITS / GMRQ / C-K，以及“截短数据集”检查。

### 原文引用

- `宋开元#2.2.2.1`：“在构建过程中若发现某些构象变化过程采样不充分，也可有针对性地进适应性采样（adaptive sampling）。”
- `王灵燕#3.2.4`：240 条 100 ns 轨迹，累计 12–24 µs 的分段收敛性测试。
- `林梦娜#2.1.3` / `#3.1.3`：三轮偏势 MD 采样，MHC-I 共 241 条 100 ns，gp41 共 238 条 100 ns（合计约 23.8 µs）。

### 对应 CLI 命令与产物

```bash
# 模块外：产生并做 PBC 校正的轨迹
pdb-md md init --template -o run.yaml
pdb-md md run run.yaml --yes
# 产物：<run_name>/07_pbc/repN/<prefix>_5center.xtc

# 模块内：声明输入
pdb-md msm init --template -o msm.yaml
# 编辑 input.topology / input.trajectories / input.pbc_state
pdb-md msm doctor
```

本阶段没有 `msm` 产物；`featurize` 会写 `features/time_meta.json` 记录解析到的时间元数据。

---

## 2. 特征化（featurization）

### 目的

把每帧的笛卡尔坐标压缩成与慢过程相关的低维描述符，降低冗余、保留动力学信息。常用距离、接触、二面角、RMSD 等。

### 输入 / 输出（文件与格式）

- 输入：拓扑 + 轨迹（`input` 段）、`features` 块列表。
- 输出：
  - `features/<name>.npy`：`float32`，形状 `(n_frames, n_features)`，按块分别保存。
  - `features/manifest.json`：块的顺序、列偏移、每块的列数。
  - `features/time_meta.json`：每轨迹帧数、帧间隔、trim/stride 后的有效帧数。

支持的块类型（`features[].kind`）：

| kind | 说明 | 关键字段 |
|---|---|---|
| `distances` | 原子对距离（Å） | `selections`、`pairs`、`mode`、`max_pairs` |
| `contacts` | 接触数/最小重原子距离 | `cutoff_nm`、`scheme` |
| `dihedrals` | `phi_psi` 或指定二面角 | `type` |
| `rmsd` | 相对参考帧的 RMSD | `selection`、`reference` |

`mode` 的三种展开方式：

- `all`：两个选择集的笛卡尔积，特征数 = `|A| × |B|`。
- `min`：每个选择对一个特征（两组原子间最小距离）。
- `explicit`：`pairs` 直接写原子索引（或单原子选择名），逐对计算。

### 关键参数与论文取值

- **论文原文**：王灵燕 `#3.2.4` 选 2006 个重原子距离对（dp1），并在 dp1–dp9 间用 ITS/GMRQ 比较。宋开元 `#3.1.6` 用四组距离：1200 + 1152 + 807 + 13 = 3172 个原子对。田佳琪 `#3.2.4` 用 dp1–dp4 比较，最终选 dp1；TDG 章节 `#4.2.4` 的 dp1 为 1314 个距离对。林梦娜 `#2.1.3` 用 3888 个距离对（MHC-I），`#3.1.3` 用 2592 个距离对（gp41 NHR）。郝志强 `#4.2.3` 写“配体-蛋白质接触（仅考虑重原子），默认距离截值为8Å”。崔晓晨 `#4.2.4` 用重原子（N、Cα、C、O、Cβ）作为输入特征。
- **本模块**：默认按 `features` 块声明；距离与 RMSD 从 mdtraj 的纳米换算为 Å，二面角保持弧度。没有内置“重原子坐标”特征；崔晓晨的 DRIDFeaturizer 坐标特征不能逐字复现，需改用距离/二面角近似（见 [`02-reproduce.md`](02-reproduce.md)）。

### 检查方法

- `manifest.json` 的列数与 `*.npy` 的 `shape[1]` 一致。
- 特征矩阵无 `NaN/Inf`，方差非零；否则 tICA 会退化。
- `mode: all` 展开后的对数超过 `max_pairs` 会直接报错；此时改用 `mode: min` 或缩小选择集。
- 用不同特征集分别跑 ITS，比较最慢时间尺度是否被保留（论文常用做法）。

### 原文引用

- `王灵燕#3.2.4`：“本研究中选择重原间的距离对作为输入特征，总共选择了9个不同的距离对”
- `宋开元#3.1.6`：“我们先将所有的构象数据分割为百个微态（microstate）。”
- `郝志强#4.2.3`：“SMD构象被特征化为配体-蛋白质接触（仅考虑重原子），默认距离截值为8Å。”

### 对应 CLI 命令与产物

```bash
pdb-md msm stage featurize msm.yaml
# 产物：features/*.npy, features/manifest.json, features/time_meta.json
```

---

## 3. tICA（time-structure independent component analysis）

### 目的

在含时滞的协方差意义上寻找最慢的线性投影，把高维特征降到少数几个慢变量（tICs）。相比 PCA，tICA 显式利用时间信息，更适合描述构象转变。

### 输入 / 输出（文件与格式）

- 输入：`features/*.npy`、`features/manifest.json`、`features/time_meta.json`。
- 输出：
  - `tica/projection.npy`：`(n_frames, dim)` 的拼接投影。
  - `tica/eigenvalues.npy`：后端可提供时的奇异值/特征值；否则为空数组。
  - `tica/meta.json`：`method`、`dim`、`lag_frames`、`lag_ns`、后端名/版本。

### 关键参数与论文取值

- **论文原文**：王灵燕 4 个 tICs、tICA lag 20 ns；宋开元 4 个 tICs、20 ns；田佳琪 4 个 tICs、ppGalNAc-T2 与 TDG 的 tICA lag 均为 20 ns（TDG 的 MSM lag 为 30 ns）；林梦娜 4 个 tICs；郝志强先投影到前 5 个 tIC 选代表构象，最终 MSM 用前 2 个 tIC、MSM lag 15 ns；崔晓晨 tICA lag 在 5/10/15 ns 中选 5 ns。
- **本模块**：`decomposition.method` 在 v1 **只支持 `tica`**；`pca` 会被配置校验拒绝并提示 `only "tica" is implemented in v1`（后端只实现了 tICA 路径）。`dim` 默认 4，`lag_ns` 默认 20。tICA 的 lag 与 MSM 的 `msm.lag_ns` 是两个独立参数。

### 检查方法

- ITS 曲线随 tIC 数增加是否收敛（王灵燕用 2–5 个 tICs 对比）。
- 投影是否覆盖所有盆地、是否出现断裂（采样不足的信号）。
- 不同 tICA lag 下最慢时间尺度是否稳定。

### 原文引用

- `王灵燕#3.2.4`：“MSM构建过程中，tICA成分数、tICA相关滞后时间和微观态个数分别设为4、20ns和500”
- `田佳琪#3.2.4`：“本论中，所tIC数量为4”
- `宋开元#3.1.6`：“我们最终选择tICA相关时间为20-ns、微态个数为500进行后续分析。”

### 对应 CLI 命令与产物

```bash
pdb-md msm stage tica msm.yaml
# 产物：tica/projection.npy, tica/eigenvalues.npy, tica/meta.json
```

---

## 4. 聚类（clustering / discretization）

### 目的

把连续的 tICA 投影离散成有限个微态（microstates），使帧可以映射为离散轨迹（dtraj），从而统计转移计数。

### 输入 / 输出（文件与格式）

- 输入：`tica/projection.npy`、`features/time_meta.json`。
- 输出：
  - `cluster/dtrajs.npy`：object array，每条轨迹一个 `int` 数组；用 `np.load(..., allow_pickle=True)` 读取。
  - `cluster/centers.npy`：每个微态的中心（在 tICA 空间）。
  - `cluster/meta.json`：`method`、`n_microstates`、实际中心数、后端信息。

### 关键参数与论文取值

- **论文原文**：王灵燕 500 个微态，K-centers；宋开元 500（网格中比较 500/600/700/800）；田佳琪 500；林梦娜 500（网格 500–800）；郝志强 k-means 600；崔晓晨 K-centers 100（野生型）/ 50（突变型），网格 50–400。
- **本模块**：`cluster.method: kcenters | kmeans`。`kcenters` 是仓库内实现的**确定性贪心最远点**算法：第一个中心取离全局均值最近的点，之后每次取离已选中心集合最远的点，最后按最近中心打标签；平局一律取最小索引，`seed` 不参与随机性。`kmeans` 交给 deeptime。

### 检查方法

- 实际中心数 = `n_microstates`（除非上游帧数不足，会报错）。
- 每个微态至少分到若干帧；大量空微态意味着 `n_microstates` 过大或采样不足。
- 换不同 `n_microstates` 重跑 ITS，最慢时间尺度应基本不变（论文的 MSMBuilder 经验）。

### 原文引用

- `王灵燕#3.2.4`：K-centers，500 个微态；`#2.2.2` 说明 K-centers 产生近似等半径的微态。
- `林梦娜#2.1.3`：“利tICA法将MD模拟数据投影到4个最的成分中，然后k-centers法将投影的低维数据聚类成500个微态”
- `崔晓晨#4.2.4`：“我们通过降维过程后的数据采K-centers法得到微观状态。”

### 对应 CLI 命令与产物

```bash
pdb-md msm stage cluster msm.yaml
# 产物：cluster/dtrajs.npy, cluster/centers.npy, cluster/meta.json
```

---

## 5. MSM 计数与转移概率矩阵（TCM / TPM）

### 目的

在给定滞后时间 τ 下统计微态间的转移次数（TCM），归一化为转移概率矩阵（TPM）；TPM 的特征分解给出平衡分布与动力学时间尺度。

### 输入 / 输出（文件与格式）

- 输入：`cluster/dtrajs.npy`、`msm.lag_ns`、`msm.reversible`、`msm.connectivity`。
- 输出：
  - `msm/counts.npy`：计数矩阵（float）。
  - `msm/tpm.npy`：行随机 TPM。
  - `msm/eigenvalues.npy`：按降序排列，首个为平衡特征值 1。
  - `msm/its.csv`：`lag_frames,lag_ns,timescale_ns_1,...`。
  - `msm/state_map.npy`：保留状态到原始微态的映射。
  - `msm/centers.npy`：裁剪连通集后的中心。
  - `msm/meta.json`：滞后、可逆性、连通性策略、丢弃状态等。

### 关键参数与论文取值

- **论文原文**：宋开元 `#2.2.2.5` 描述 TCM→TPM；为满足细致平衡，可把 TCM 与其转置平均，或用最大似然法。王灵燕/宋开元/田佳琪的 MSM lag 均为 20 ns；田佳琪 TDG 章节为 30 ns；郝志强 15 ns；崔晓晨 5 ns。
- **本模块**：默认 `msm.lag_ns: 20`、`reversible: true`、`connectivity: largest`。TPM 由 deeptime 的 `MaximumLikelihoodMSM` 估计；`connectivity: largest` 会把**有向强连通**的最大集合之外的状态裁掉，并在 `msm/meta.json` 记录被丢弃状态及帧数；`connectivity: error` 则直接报错，绝不静默裁剪。

### 检查方法

- TPM 每行和为 1；计数矩阵非负。
- `n_states_connected` 是否明显小于 `n_microstates`；若是，说明有大量瞬时/吸收态。
- 特征值是否落在 `[-1, 1]`，首个是否为 1。
- 不同 lag 下 ITS 是否平台化（见 §6）。

### 原文引用

- `宋开元#2.2.2.5`：先统计 TCM，再归一化为 TPM；并讨论细致平衡与最大似然估计。
- `王灵燕#3.2.4`：“MSM构建过程中，tICA成分数、tICA相关滞后时间和微观态个数分别设为4、20ns和500”

### 对应 CLI 命令与产物

```bash
pdb-md msm stage build msm.yaml
# 产物：msm/counts.npy, msm/tpm.npy, msm/eigenvalues.npy,
#       msm/its.csv, msm/state_map.npy, msm/centers.npy, msm/meta.json
```

---

## 6. 隐含时间尺度（ITS）

### 目的

用 TPM 的第 k 个特征值 μ_k(τ) 估计第 k 个慢过程的时间尺度：

```
t_k(τ) = -τ / ln μ_k(τ)
```

当 t_k(τ) 随 τ 增大而平台化时，认为模型在 τ 处近似马尔可夫。

### 输入 / 输出（文件与格式）

- 输入：`validate.lag_grid_ns`（默认 `[10, 20, 30, 40]`）、微态标签。
- 输出：
  - `msm/its.csv`：`build` 阶段的 ITS 曲线（`lag_frames,lag_ns,timescale_ns_1,...`）。
  - `validate/its_grid.csv`：`dim,n_microstates,lag_ns,lag_frames,n_states_connected,timescale_ns_1,...`，每个网格点一行。
  - `report/its.png`（若配置了 `report.figures: [its, ...]`）。

### 关键参数与论文取值

- **论文原文**：王灵燕 20 ns 后平台；宋开元 20 ns；田佳琪 ppGalNAc-T2 20 ns、TDG 30 ns；郝志强 15 ns；崔晓晨 5 ns。论文通常把“曲线平台化 + 最慢时间尺度稳定”作为选 lag 的依据。
- **本模块**：`validate.lag_grid_ns` 控制网格；`build` 只算一条 `msm.lag_ns` 的模型，而 `validate` 会为每个 `(dim, n_microstates, lag_ns)` 组合重建模型并写 ITS。无法估计的 lag 写 `NaN` 行，不中断整个网格。

### 检查方法

- 最慢几条 ITS 是否在候选 lag 之后进入平台。
- 平台高度是否随 `n_microstates` / `dim` 剧烈变化；若变化大，说明离散化或降维不稳定。
- 结合 GMRQ 与 C-K，不要只看 ITS（论文也强调 ITS 只用了特征值，忽略特征向量）。

### 原文引用

- `王灵燕#3.2.4`：所有 ITS 曲线在 20 ns 后趋于平缓，选 20 ns。
- `宋开元#3.1.6`：“滞后时间设置为20ns”
- `田佳琪#3.2.4`：“所有隐含时间尺度曲线在MSM滞后时间（lagtime）为20ns后均趋于平稳”
- `郝志强#4.2.5`：“ITS作为MSM滞后时间τ的函数表明马尔科夫滞后时间为15ns”

### 对应 CLI 命令与产物

```bash
pdb-md msm stage validate msm.yaml
# 产物：validate/its_grid.csv, validate/selection.json
# 图：report/its.png（需跑 report）
```

---

## 7. GMRQ（generalized matrix Rayleigh quotient）

### 目的

用交叉验证打分选择超参数（特征集、tIC 数、微态数、tICA lag），降低过拟合风险。GMRQ 越高，说明模型在留出数据上保留的慢动力学越多。

### 输入 / 输出（文件与格式）

- 输入：`validate.dim_grid`、`microstate_grid`、`lag_grid_ns`、`gmrq_folds`、`gmrq_train_fraction`、`gmrq_score_dim`。
- 输出：
  - `validate/gmrq.csv`：`dim,n_microstates,lag_ns,fold,score`，每个网格点每折一行。
  - `validate/selection.json`：推荐网格点（最高中位 GMRQ；平局依次比较最长领先时间尺度、较小 `dim`）及判据。
  - `report/gmrq.png`。

### 关键参数与论文取值

- **论文原文**：王灵燕 `#3.2.4` 对 9 组距离对、8 种微态数（100–800）、4 种 tIC 数、4 种 tICA lag 分别做 **50 次 GMRQ 交叉验证，训练/测试 1:1**。崔晓晨 `#4.2.4` 对 3 种 tICA lag × 3 或 5 种微态数各做 50 次 GMRQ 交叉验证。
- **本模块**：`gmrq_folds` 默认 50，`train_fraction` 默认 0.5，`score_dim` 默认 3。实现是 MSMBuilder GMRQ 的**再实现近似**：每折在训练集上估计 MSM，在测试集上估计同状态空间的 MSM，得分取**测试 MSM 的前 `score_dim` 个最大特征值之和**（包含平稳特征值 1）。多轨迹时按轨迹划分训练/测试；单轨迹时按帧切成“前段训练 + 后段分块测试”。这不是 MSMBuilder 原始 Rayleigh 商估计器，数值不可与论文表格逐项对比。

### 检查方法

- 训练/测试得分是否接近；只有测试高、训练低通常意味着切分泄漏或样本相关。
- 最优超参数是否同时被 ITS 支持；GMRQ 与 ITS 冲突时优先看物理可解释性与 C-K。
- 增加 `n_microstates` 时 GMRQ 是否单调上升（过拟合征兆）。论文中 GMRQ 在 500 微态处最高，而不是越多越好。
- 轨迹数太少或轨迹间高度相关时，按轨迹切分仍可能泄漏；此时 GMRQ 只能作为相对比较。

### 原文引用

- `王灵燕#3.2.4`：“训练集与测试集的例为1:1”；每个参数组 50 次交叉验证。
- `崔晓晨#4.2.4`：“矩阵瑞利商（GeneralizedMatrixRayleighQuotient，GMRQ）的打分值来选择MSM的超参数”
- `宋开元#2.2.2.5`：GMRQ 为 TPM 前 m 个最大特征值之和；原文提醒“这些法背后的假设为最慢的动学过程是人们所感兴趣的过程，但这一假设并不总是成”。

### 对应 CLI 命令与产物

```bash
pdb-md msm stage validate msm.yaml
# 产物：validate/gmrq.csv, validate/selection.json
# 图：report/gmrq.png
```

---

## 8. C-K 验证（Chapman–Kolmogorov test）

### 目的

直接比较 MSM 预测的 `T(kτ)` 与轨迹在 `kτ` 上直接统计的转移概率，检验马尔可夫性。它比 ITS 更严格，因为同时使用了特征值和特征向量。

### 输入 / 输出（文件与格式）

- 输入：推荐网格点（来自 `selection.json`）、`validate.ck_lags`（默认 `[1, 2, 3, 4]`）、`validate.bootstrap`（默认 100）。
- 输出：
  - `validate/ck.csv`：每行一个宏观态对 × 一个 lag 倍数；列含 `msm_prob`、`md_prob`、`ci_low`、`ci_high`。
  - `report/ck.png`。

### 关键参数与论文取值

- **论文原文**：王灵燕 `#3.2.4` 用 100 次 bootstrap 生成 7×7 TPM，取 k=1,2,3,4，比较 MSM 预测与原始轨迹统计，95% 置信区间内一致。宋开元 `#3.1.6` 对前 20 个最占微态做 C-K。林梦娜对前 12 个微态做 C-K（MSM lag 20 ns）。
- **本模块**：在推荐网格点上计算 C-K；`ck_lags` 是相对基础 lag 的倍数；当 `bootstrap > 0` 且至少两条轨迹时，按轨迹重采样并给出 2.5/97.5 分位区间；否则 `ci_low/ci_high` 为 `NaN`。实际使用的亚稳态数可能小于配置值，记录在 `selection.json` 的 `criteria.ck`。

### 检查方法

- `md_prob` 是否落在 `ci_low..ci_high` 内；系统性偏离说明 lag 太短、离散化太粗或采样不足。
- 误差来源分两类：**离散误差**（微态划分）与**统计误差**（有限采样）；增大微态数可降前者但升后者，需要折中。
- 只用一两条轨迹时 bootstrap 无意义（区间为 `NaN`），应补充轨迹。

### 原文引用

- `王灵燕#3.2.4`：“设置k分别为1、2、3和4”；95% 置信区间。
- `宋开元#2.2.2.5`：C-K 误差主要来自离散误差和有限采样导致的系统误差。

### 对应 CLI 命令与产物

```bash
pdb-md msm stage validate msm.yaml
# 产物：validate/ck.csv（以及 validate/selection.json 中的 ck 判据）
```

---

## 9. PCCA+ 粗粒化（macrostate）

### 目的

把数百个微态合并成少数宏观态（亚稳态），便于解释机制、计算宏观态间 MFPT 与通量。PCCA+ 利用 TPM 的主要特征向量做软划分，比 PCCA 更稳健。

### 输入 / 输出（文件与格式）

- 输入：`msm/tpm.npy`、`msm/eigenvalues.npy`、`macro.n_macrostates`、`macro.method: pcca+`。
- 输出：
  - `macro/memberships.npy`：`(n_microstates, n_macrostates)` 软隶属度，每行和为 1。
  - `macro/coarse_tpm.npy`：`M.T @ TPM @ M` 再行归一化。
  - `macro/stationary.npy`：宏观态平衡分布。
  - `macro/meta.json`：宏观态数与选择方式。

### 关键参数与论文取值

- **论文原文**：王灵燕 500→7；宋开元 500→6；田佳琪 ppGalNAc-T2 500→5、TDG 500→9；林梦娜 MHC-I 500→4、gp41 500→6；郝志强 600→6（并比较 3 态模型），使用 PCCA++；崔晓晨 100→4（野生型）/ 50→3（突变型）。
- **本模块**：`macro.method` 只支持 `pcca+`；`n_macrostates` 为整数时直接使用；为 `null` 时（仅允许在未启用 `tpt` 时）按特征值谱最大间隙估计，并夹在 `[2, min(10, n_states)]`。**宏观态数是主观选择**，模块不会替你判断生物学合理性。

### 检查方法

- 隶属度是否接近 0/1（软硬程度）；过度混合说明宏观态数不合适。
- 宏观态平衡分布是否覆盖所有盆地。
- 换 `n_macrostates` 重跑，看结论（主要路径、限速步）是否稳定。
- 与自由能投影（前两个 tIC）对照，确认宏观态对应可见的盆地。

### 原文引用

- `王灵燕#3.2.4`：“然后采PCCA+将500个微观态合并为7个亚稳态进行后续动力学以及机制分析。”
- `宋开元#3.1.6`：“将500个微态划分为六个宏观态（macrostate）进分析”
- `田佳琪#3.2.4`：“我们通过MSMbuilder3.8软件包的PCCA+算法进步将500个微态划分为9个亚稳态。”
- `郝志强#4.2.5`：“宏态数量的选择仍然是个开放式问题”

### 对应 CLI 命令与产物

```bash
pdb-md msm stage macro msm.yaml
# 产物：macro/memberships.npy, macro/coarse_tpm.npy,
#       macro/stationary.npy, macro/meta.json
```

---

## 10. TPT 与 MFPT（动力学分析）

### 目的

在宏观态模型上定义源态 A 与汇态 B，计算净通量、主要反应路径及平均首次通过时间（MFPT），回答“从哪里走、走多快、哪一步是限速步”。

### 输入 / 输出（文件与格式）

- 输入：`macro/coarse_tpm.npy`、`tpt.source`、`tpt.sink`。
- 输出：
  - `tpt/fluxes.csv`：非零净通量转移，按通量降序。
  - `tpt/pathways.json`：主要路径（状态序列、概率、通量）与总通量。
  - `tpt/mfpt.npy`：宏观态 MFPT 矩阵，单位是宏观态 lag。
  - `tpt/meta.json`：源/汇、宏观态数、总通量、路径数、后端信息。

### 关键参数与论文取值

- **论文原文**：王灵燕用 TPT 识别主要翻转路径与 MFPT；宋开元 `#2.2.3` 给出提交者概率、有效通量、净通量与 MFPT 公式；林梦娜用 TPT + 10 ms MC 轨迹 + bootstrap 计算 MFPT 与宏观态占比；郝志强用 TPT 研究 UDP-Glc 加载路径。
- **本模块**：`tpt.source` / `tpt.sink` 是宏观态索引（从 0 开始），必须满足 `0 <= idx < n_macrostates`。TPT 与 MFPT 由后端（默认 deeptime）计算；`fluxes.csv` 过滤 `from == to` 和 `flux <= 1e-12`。MFPT 单位是**宏观态 lag 的倍数**，不是 ns；要换成 ns 需乘以 `msm.lag_ns`（宏观态 lag 由微态 lag 继承）。

### 检查方法

- 源/汇是否对应论文定义的未结合/结合态；索引错位会得到无意义路径。
- 路径概率之和是否接近 1；总通量是否非零。
- MFPT 矩阵对角线为 0，非对角为正；与论文报告的 µs/ms 量级对照时先做单位换算。
- 主要路径是否与自由能盆地顺序一致。

### 原文引用

- `宋开元#2.2.3`：TPT 的提交者概率、有效通量、净通量与 MFPT 定义。
- `王灵燕#2.2.4`：“亚稳态之间的主要转移路径及对应的通量（fluxes）可以通过转移路径理论（transitionpaththeory，TPT）[220]计算得到。”

### 对应 CLI 命令与产物

```bash
# msm.yaml 中启用：
# tpt:
#   source: 0
#   sink: 6
pdb-md msm stage tpt msm.yaml
# 产物：tpt/fluxes.csv, tpt/pathways.json, tpt/mfpt.npy, tpt/meta.json
```

---

## 11. FES 与增强采样后处理（`pdb-md fes`）

### 目的

从增强采样（metadynamics / umbrella sampling）数据估计自由能面（FES），或对偏置轨迹做重加权，得到无偏分布。它也可以为 MSM 的 tICA/FES 图提供自由能背景。

### 输入 / 输出（文件与格式）

- **metadynamics**：
  - 输入：PLUMED `HILLS` 文件，列约定为 `time, cv1[, cv2], sigma1[, sigma2], height[, biasf]`。**v1 的 `fes metad` 只接受 HILLS，不接受 COLVAR**；COLVAR 必须用 `fes reweight`。
  - 输出：`bias_surface.csv`（偏置势网格）；给出 `--bias-factor γ>1` 时另写 `fes.csv`。
- **reweight**：
  - 输入：PLUMED `COLVAR` 文件（`#! FIELDS` 头）、偏置列名/索引、温度、CV 列、直方图范围。
  - 输出：`fes.csv`、`histogram.csv`、`effective_sample_size.json`（ESS 与帧数）。
- **WHAM**：
  - 输入：`--windows` 目录，含 `tpr-files.dat` 与 `pullf-files.dat`。
  - 输出：`pmf.xvg`、`histo.xvg`（调用外部 `gmx wham`）。

### 关键参数与论文取值

- **论文原文**：王灵燕 `#2.1.4` 使用 MetaD / WT-MetaD / umbrella sampling；普通 MetaD 收敛时 `F(s) = -V_G(s,t)`。宋开元 `#2.2.2.1` 把 SMD/TMD/REMD 作为初始采样，再用无偏 MD 充分采样。
- **本模块**：

  普通 metadynamics 的收敛估计为：

  ```
  F=-V
  ```

  well-tempered metadynamics（WT-MetaD，γ > 1）的收敛估计为：

  ```
  F = -V·γ/(γ-1)
  ```

  其中 `V` 是沉积偏置势，`γ` 是 bias factor。该关系来自 `V(s) = -((γ-1)/γ) F(s)`。**它取代旧版文档中把 WT-MetaD 写成 `-V` 除以 `(1+γ)` 的错误关系**；`γ = 1` 时变换无定义，模块会拒绝 `bias_factor <= 1`，普通 MetaD 请用 `bias_factor=None`。

  `pdb-md fes metad` 默认只写偏置面；只有显式给出 `--bias-factor` 才写 `fes.csv`。`reweight` 用 `exp(bias/kBT)` 做重要性重加权，并报告 ESS；ESS 过低说明重加权不可信。`wham` 只是 `gmx wham` 的薄封装，需要外部 GROMACS。

### 检查方法

- HILLS 列数必须是 4–7；COLVAR 必须有 `#! FIELDS` 头，否则按列名解析会失败。
- WT-MetaD 的 γ 必须 > 1；普通 MetaD 不要传 γ。
- 看 `effective_sample_size.json`：ESS 远小于帧数时，FES 只在采样充分的区域可信。
- 检查 FES 是否覆盖 CV 的物理范围，边缘是否因外推而虚假。
- WHAM 的窗口重叠是否足够；`gmx wham` 的统计误差是否可接受。

### 原文引用

- `王灵燕#2.1.4`：“当模拟达到收敛，通过偏置势 $( V _ { G } )$ 计算得到体系的由能F(s)”；并给出普通 MetaD 的 `F(s) = -V_G(s,t)`。
- `王灵燕#2.1.4`：WT-MetaD 的 Gaussian 高度按 `w = w_0 exp(-[V_G(s,t)/ΔT])` 衰减。
- `宋开元#2.2.2.1`：SMD/TMD/REMD 用于初始采样，随后无偏 MD 充分采样。

### 对应 CLI 命令与产物

```bash
# 1) 普通 metadynamics：只写偏置面（v1 仅 HILLS）
pdb-md fes metad --hills HILLS --out fes/ --temp 310

# 2) WT-MetaD：额外写 F = -V·γ/(γ-1)
pdb-md fes metad --hills HILLS --out fes/ --temp 310 --bias-factor 20

# 3) 对偏置 COLVAR 重加权
pdb-md fes reweight --colvar COLVAR --bias-col bias --out rw/ --temp 310 \
  --cv-col cv1 --cv-col cv2 --ranges "0:3" --ranges "0:3"

# 4) umbrella sampling WHAM
pdb-md fes wham --windows windows/ --out wham/
```

产物：`fes/bias_surface.csv`、`fes/fes.csv`、`rw/fes.csv`、`rw/histogram.csv`、`rw/effective_sample_size.json`、`wham/pmf.xvg`、`wham/histo.xvg`。

---

## 12. 报告阶段（report）

### 目的

把模型、验证与动力学结果汇总成可复现的 Markdown 报告与图，便于审阅和归档。

### 输入 / 输出（文件与格式）

- 输入：上游全部产物。
- 输出：`report/report.md`（固定章节：Run summary、Engine、Inputs、Features、Model、Validation、Macrostates、Kinetics、Figures、Reproducibility）与 `report/<figure>.png`。
- 图列表由 `report.figures` 控制；`flux`/`mfpt` 在没有 `tpt` 时跳过；`tica_projection`/`fes` 在 `decomposition.dim < 2` 时跳过。

### 关键参数与论文取值

- **论文原文**：论文通常把 ITS、GMRQ、C-K、自由能投影、宏观态网络与 MFPT 作为标准图。
- **本模块**：`report.formats` 在 v1 **只接受 `["md"]`**（会输出 Markdown；`html` 会被配置校验拒绝）；图为 best-effort，matplotlib 缺失时不会让整个运行失败：`report.md` 仍写出全部固定章节，并在 Figures 段注明 `figures skipped: matplotlib not installed`，不生成 PNG。报告中的 `pbc_state` 原样记录，不会替你判断轨迹是否真的已校正。

### 检查方法

- `report.md` 的 Reproducibility 段是否包含配置哈希、引擎版本、输入路径。
- 图是否与 CSV 数值一致（抽查 ITS 平台、GMRQ 最优折、C-K 区间）。
- 归档时把 `msm.yaml`、`state.json`、`report/report.md` 与关键 CSV 一起保存。

### 原文引用

- `王灵燕#3.2.4`：以 ITS 曲线（图 3-9 至 3-11）、GMRQ 交叉验证（图 3-12、3-13）、C-K（图 3-14）和截短数据集自由能投影（图 3-16）作为标准结果图。
- `宋开元#3.1.6`：以 ITS 网格（图 3-5 至 3-8）、C-K（图 3-9）和宏观态网络作为结果呈现。
- `郝志强#4.2.5`：以 ITS/C-K（图 4-2、4-3）与自由能投影（图 4-4）选择宏观态数。

**【本模块】** 的 `report.md` 固定章节与上述论文的图表组织对应，但图的数量与样式是工程实现；缺少 matplotlib 时只保证 `report.md`。

### 对应 CLI 命令与产物

```bash
pdb-md msm stage report msm.yaml
# 产物：report/report.md, report/*.png
```

---

## 13. 一页速查：论文参数 vs 本模块默认值

| 项目 | 论文常见取值 | 本模块默认 | 备注 |
|---|---|---|---|
| 轨迹 | 100 ns × 200–250 条 | 由用户提供 | 模块不产生轨迹 |
| 特征 | 距离对 / 接触 / 重原子坐标 | 距离、接触、二面角、RMSD | 不支持笛卡尔坐标特征 |
| tICA | 4 个 tIC，lag 5–20 ns | `dim: 4`, `lag_ns: 20` | v1 仅 tICA（`pca` 被拒绝） |
| 聚类 | K-centers，500 微态 | `kcenters`, 500 | 仓库内确定性实现 |
| MSM lag | 5–30 ns | 20 ns | 必须用 ITS/C-K 复核 |
| 宏观态 | PCCA+/PCCA++，3–9 个 | `pcca+`，用户给 `n_macrostates` | 数量主观 |
| 验证 | ITS + GMRQ + C-K | 三者都有 | GMRQ 为近似实现 |
| 软件 | MSMBuilder 3.8 / PyEMMA 2.5.7 | deeptime | 可用 `engine.name` 切换 |

更细的逐论文参数、逐项偏差和可复现 YAML，见 [`01-thesis-evidence.md`](01-thesis-evidence.md)、[`02-reproduce.md`](02-reproduce.md) 与 [`03-pitfalls.md`](03-pitfalls.md)。
