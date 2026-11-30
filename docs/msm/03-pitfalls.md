# 常见陷阱：MSM 构建中的错误来源与本模块的边界

本文件列出 `pdb-md msm` 使用中最容易出错的地方。每条都分成：

- **现象 / 原因**：你会看到什么、为什么会发生。
- **【论文原文】**：六篇论文中对应的陈述（只做证据，不是本模块的行为）。
- **【本模块】**：当前代码的工程选择与限制。
- **检查 / 处理**：可执行的排查步骤。

> 统一原则：**论文里的“收敛”是在论文体系、论文轨迹、论文工具链上验证过的；换体系必须重做验证。** 本模块不会替你判断生物学合理性。

---

## 1. 采样收敛与自适应采样

### 现象 / 原因

- ITS 曲线不平台、C-K 偏差大、GMRQ 训练/测试差距大。
- 新加轨迹后出现新的微态/盆地，说明之前的采样没有覆盖慢过程。
- 单条长轨迹“看起来很长”，但只探索了一个盆地；MSM 需要的是**多条起点分散的短轨迹**，不是一条超长轨迹。

### 【论文原文】

> 在构建过程中若发现某些构象变化过程采样不充分，也可有针对性地进适应性采样（adaptive sampling）。

（宋开元 `#2.2.2.1`）

> 质量的MSM要求在可的MD轨迹中有够数量的转移计数，所以轮MD采样通常是不够的。因此，有必要执适应采样

（郝志强 `#2.4.2.6`）

论文的典型做法：先用 SMD/TMD/REMD 生成初始路径，再沿路径做无偏 MD；用截短数据集（如 70/80/90/100 ns）检查 ITS 与新盆地是否随采样增加而消失。

### 【本模块】

- `pdb-md msm` **不执行 MD，也不实现自适应采样闭环**。它只消费 `input.trajectories` 指定的轨迹集合。
- 自适应采样需要在模块外完成：用 `pdb-md md` 产生新一轮轨迹，把新轨迹加入 glob，再重跑 `featurize` 之后的阶段。
- `state.json` 的输入哈希会检测轨迹变化并触发重跑；不会自动判断“采样是否足够”。

### 检查 / 处理

1. 用 `validate` 的 ITS 网格看最慢时间尺度是否平台。
2. 做截短数据集检查：分别只用每条轨迹前 70/80/90/100 ns，比较 ITS 与自由能投影。
3. 用 `report/tica_projection.png` 或 `report/fes.png` 看是否出现孤立、未连接的盆地。
4. 若轨迹数少于 ~50 条，GMRQ 的按轨迹切分会很不稳定，C-K 的 bootstrap 区间也可能过窄。

---

## 2. 微态连通性（connected set）

### 现象 / 原因

- TPM 中出现“只进不出”的吸收态，或某些微态只有自转移。
- PCCA+ 把这些态随机分到某个宏观态，导致宏观态边界和通量失真。
- 直接对不可约性不成立的计数矩阵做可逆估计，会失败或给出不可信结果。

### 【论文原文】

> 实际应用中由于采样不充分或统计误差的存在，使得直接由TCM计算得到TPM往往不满细致平衡

（宋开元 `#2.2.2.5`）

论文通常没有显式报告“裁掉了多少微态”，而是通过增加采样、调整微态数或 PCCA 的鲁棒性来处理。

### 【本模块】

- `msm.connectivity: largest`（默认）会基于 **lag-1 有向强连通** 的最大集合裁剪微态，并把被裁帧从 dtraj 中删除（轨迹在缺失处断开），映射写入 `msm/state_map.npy`，丢弃状态及帧数写入 `msm/meta.json`。
- `msm.connectivity: error` 不裁剪，直接报错并列出被丢弃状态，适合“宁可失败也不静默改数据”的场景。
- 注意：有向强连通会裁掉“进入后不再离开”的吸收态；这与“无向连通分量”不同，是更保守、更适合可逆 MSM 的定义。

### 检查 / 处理

1. 看 `msm/meta.json` 的 `n_states_connected` 与丢弃状态列表。
2. 若丢弃比例很高（例如 > 20%），优先增加采样或减少 `n_microstates`，而不是接受裁剪。
3. 用 `connectivity: error` 复跑一次，确认被裁状态是否真的是采样伪影。
4. 裁剪后 `state_map` 会改变微态索引，`macro`/`tpt` 的索引都基于裁剪后的模型；不要拿旧索引解释新结果。

---

## 3. 滞后时间（lag）选择

### 现象 / 原因

- lag 太短：TPM 不满足马尔可夫性，ITS 随 lag 上升，C-K 偏差大。
- lag 太长：慢过程被“跨过”，转移计数稀疏，ITS 反而下降或噪声变大。
- 把 tICA lag 与 MSM lag 混为一个参数。

### 【论文原文】

> MSM构建过程中，tICA成分数、tICA相关滞后时间和微观态个数分别设为4、20ns和500

（王灵燕 `#3.2.4`；tICA lag 与 MSM lag 都是 20 ns，但这是两个参数）

> 滞后时间设置为20ns

（宋开元 `#3.1.6`）

> ITS作为MSM滞后时间τ的函数表明马尔科夫滞后时间为15ns

（郝志强 `#4.2.5`）

### 【本模块】

- `decomposition.lag_ns` 是 tICA 的时滞；`msm.lag_ns` 是 TPM 的滞后。两者独立，默认都为 20 ns。
- `build` 只估计 `msm.lag_ns` 一个模型；`validate` 用 `lag_grid_ns` 扫多个 lag 并写 `validate/its_grid.csv`。
- 无法估计的 lag 在 ITS 中写 `NaN`，不会中断整个网格。

### 检查 / 处理

1. 看 `validate/its_grid.csv` 的最慢几列是否在候选 lag 后平台。
2. 同时看 GMRQ 与 C-K；不要只凭 ITS 选 lag（ITS 只用特征值，忽略特征向量）。
3. 选 lag 后固定它，再比较不同 `dim` / `n_microstates`；不要在每次比较时都改 lag。

---

## 4. GMRQ 过拟合

### 现象 / 原因

- GMRQ 随微态数单调上升，误以为“越多越好”。
- 训练集分数高、测试集分数低，说明模型记住了训练轨迹的噪声。
- 轨迹之间高度相关（同一长轨迹切段、或副本间相关），按轨迹切分仍会泄漏。

### 【论文原文】

> 为了防模型的过拟合，我们采GMRQ法进步验证上述选择的参数包括输距离对、微观态个数、tICs个数和tICA相关滞后时间是否为最优参数

（王灵燕 `#3.2.4`）

论文用 50 次交叉验证、训练/测试 1:1，并同时参考 ITS；GMRQ 最高的微态数（如 500）并不是最大微态数。

### 【本模块】

- `gmrq_folds` 默认 50，`train_fraction` 默认 0.5，`score_dim` 默认 3。
- 实现是 MSMBuilder GMRQ 的**近似再实现**：每折在训练集估计 MSM，在测试集估计同状态空间 MSM，得分为**测试 MSM 前 `score_dim` 个特征值之和**（含平稳特征值 1）。它不是 MSMBuilder 原始 Rayleigh 商估计器，不能与论文分数逐项比较。
- 多轨迹：按轨迹随机划分训练/测试；单轨迹：前段训练、后段分块测试。轨迹少于 2 条时无法做真正的按轨迹交叉验证。

### 检查 / 处理

1. 同时报告训练/测试分数；若测试远低于训练，先增加轨迹或减少微态数。
2. 不要把 GMRQ 单调上升当作“继续加微态”的理由；结合 ITS 平台与 C-K。
3. 轨迹数少时，GMRQ 只用于**相对排序**，不要报绝对最优值。
4. 若轨迹来自同一长模拟的切片，按轨迹切分仍泄漏；应改用独立起点轨迹。

---

## 5. C-K 误差来源

### 现象 / 原因

- MSM 预测的 `T(kτ)` 与轨迹直接统计的 `T(kτ)` 系统性偏离。
- 误差来自两部分：**离散误差**（微态划分把不同盆地合并/把一个盆地切碎）与**统计误差**（有限采样、转移计数少）。
- 只看 ITS 会漏掉特征向量错误；C-K 同时使用特征值和特征向量，因而更严格。

### 【论文原文】

> 这其中误差主要来于离散误差和系统误差，前者是由微态划分导致，后者由采样有限导致，随着微态划分更加合理以及滞后时间τ增，误差会随之降低

（宋开元 `#2.2.2.5`）

王灵燕 `#3.2.4` 用 100 次 bootstrap 生成 7×7 TPM，取 k=1,2,3,4，并给出 95% 置信区间。

### 【本模块】

- `validate.ck_lags` 默认 `[1, 2, 3, 4]`，相对基础 lag 的倍数。
- `bootstrap > 0` 且至少两条轨迹时，按轨迹重采样并写 `ci_low/ci_high`（2.5/97.5 分位）；否则区间为 `NaN`。
- `validate/selection.json` 的 `criteria.ck` 记录实际使用的亚稳态数（配置值可能大于连通状态数）。

### 检查 / 处理

1. 看 `validate/ck.csv` 的 `md_prob` 是否落在 `ci_low..ci_high`。
2. 若偏差随 k 增大而增大，通常是 lag 太短或微态太粗。
3. 若所有区间都是 `NaN`，检查是否只有一条轨迹或 `bootstrap: 0`。
4. 增加微态数可降离散误差，但会升统计误差；用 GMRQ/ITS 找折中，而不是一味加微态。

---

## 6. 宏观态数量的主观性

### 现象 / 原因

- 同一模型取 4、5、6、7 个宏观态都能讲出“合理”的故事。
- PCCA+/PCCA++ 依赖特征值谱的间隙，但特征值往往连续，间隙不明显。
- 宏观态数改变会改变主要路径、限速步和 MFPT 的数值。

### 【论文原文】

> 宏态数量的选择仍然是个开放式问题

> 由于特征值的连续体，宏态数量的选择通常是常主观的

（郝志强 `#4.2.5`）

论文的做法：王灵燕 7、宋开元 6、田佳琪 5/9、林梦娜 4/6、郝志强 6（并与 3 态对照）、崔晓晨 4/3，都是结合自由能盆地与生物学解释人为确定的。

### 【本模块】

- `macro.n_macrostates` 为整数时直接使用；为 `null` 时（仅未启用 `tpt` 时）按特征值谱最大间隙估计，并夹在 `[2, min(10, n_states)]`。
- `tpt` 启用时 `n_macrostates` **必须有值**；省略整个 `macro:` 段会采用默认值 7（这是合法配置），只有显式写 `n_macrostates: null` 才会被拒绝。模块不会自动猜。
- 模块不会判断宏观态是否具有生物学意义，也不会自动比较多个宏观态数。

### 检查 / 处理

1. 用 `report/fes.png` / `tica_projection.png` 看自由能盆地数，作为宏观态数的上界参考。
2. 至少比较 `n_macrostates` 与 `n_macrostates ± 1`，看主要路径是否稳定。
3. 在论文/报告中明确写出宏观态数是如何选的，不要只写“PCCA+ 自动得到”。
4. `macro/memberships.npy` 的每行和为 1；若隶属度非常软，说明宏观态数可能过多或采样不足。

---

## 7. 增强采样与重加权偏差

### 现象 / 原因

- WT-MetaD 的偏置势没有收敛，直接用 `-V` 或错误比例换算会得到偏移的 FES。
- 重加权后有效样本量（ESS）极低，FES 只在少数帧上可信。
- 伞形采样窗口重叠不足，WHAM 的 PMF 在窗口间出现断裂。
- 把“偏置势”与“自由能”混为一谈：普通 MetaD 收敛时 `F=-V`，WT-MetaD 需要 γ 修正。

### 【论文原文】

> 当模拟达到收敛，通过偏置势 $( V _ { G } )$ 计算得到体系的由能F(s)

（王灵燕 `#2.1.4`；普通 MetaD 给出 `F(s) = -V_G(s,t)`）

> 在WTMetaD模拟中，每个斯函数的度为

（王灵燕 `#2.1.4`；Gaussian 高度随偏置势衰减）

### 【本模块】

- 普通 MetaD：`F=-V`。
- WT-MetaD（γ > 1）：`F = -V·γ/(γ-1)`。该关系来自 `V(s) = -((γ-1)/γ) F(s)`，**取代旧版文档中把 WT-MetaD 写成 `-V` 除以 `(1+γ)` 的错误关系**。
- `bias_factor <= 1` 会被拒绝；γ=1 无定义，普通 MetaD 请用 `bias_factor=None`。
- `fes metad` 默认只写 `bias_surface.csv`；只有给 `--bias-factor` 才写 `fes.csv`。`fes metad` 在 v1 **只接受 PLUMED HILLS，不接受 COLVAR**；带偏置列的 COLVAR 请用 `fes reweight`。
- `fes reweight` 用 `exp(bias/kBT)` 重要性重加权，并写 `effective_sample_size.json`；ESS 低时结果不可信。
- `fes wham` 是外部 `gmx wham` 的薄封装，需要 GROMACS。

### 检查 / 处理

1. 先确认偏置势是否收敛（HILLS 高度是否趋于 0 / 偏置面是否稳定），再谈 FES。
2. WT-MetaD 必须给 γ，且 γ > 1；普通 MetaD 不要给。
3. 看 `effective_sample_size.json` 的 ESS/帧数比；低于几个百分点时不要解释细节。
4. 检查 HILLS 列数（4–7）与 COLVAR 的 `#! FIELDS` 头。
5. WHAM 检查窗口重叠与 `gmx wham` 的统计误差；不要把 PMF 绝对值与实验自由能直接比较。

---

## 8. PBC 校正后的输入要求

### 现象 / 原因

- 轨迹没有做 `whole`/`nojump`/`center`，分子跨周期边界断裂；距离特征出现跳变，tICA/MSM 出现虚假慢过程。
- 只做了 `pbc mol` 但没做 `nojump`，分子在帧间“瞬移”，转移计数被污染。
- 拓扑与轨迹原子顺序不一致，距离对错位。

### 【论文原文】

> 本论中，为了更接近真实环境，我们在模拟过程中采了周期性边界条件。

（田佳琪 `#2.1.3`）

宋开元 `#3.1.5` 的 mdp 片段中明确写有：

> pbc=xyz

论文的 MD 都启用了周期性边界条件；分析前必须把轨迹还原为连续分子。

### 【本模块】

- `input.pbc_state` 只接受 `corrected | raw | unknown`，并**原样记录**在报告里；模块**不会修复** PBC，也不会因为写了 `raw` 就拒绝运行。
- 推荐输入是 `pdb-md md` 的 `07_pbc/repN/<prefix>_5center.xtc`；README 的 PBC 阶段说明 `_5center.xtc` 是下游分析的标准输入。
- `featurize` 按拓扑解析原子；拓扑与轨迹不一致会在 mdtraj 层报错或给出错误距离。

### 检查 / 处理

1. 用 VMD/PyMOL 抽查轨迹：分子是否完整、是否在帧间跳跃。
2. 确认 `input.topology` 与轨迹来自同一次 `pdb2gmx`/`tleap`，原子顺序一致。
3. 检查 `features/time_meta.json` 的帧间隔与总时长是否符合预期。
4. 若只能拿到 `raw` 轨迹，先跑 `pdb-md md pbc <run_dir> --replica N`，不要直接用 `raw` 做 MSM。

---

## 9. `mode: explicit` 与 `max_pairs` 的限制

### 现象 / 原因

- `mode: all` 把两个大选择集做笛卡尔积，特征数爆炸（例如 2000 × 2000 = 4,000,000），内存/时间不可接受。
- `max_pairs` 默认 50000；超过会直接报 `ConfigError`，提示改用 `mode: min`。
- `mode: explicit` 要求每个端点解析为**恰好一个原子**；写一个多原子 selection 会报错。
- `mode: explicit` 的 `pairs` 是原子索引（0-based）或单原子选择名，不是残基名。

### 【论文原文】

论文没有 `max_pairs` 这种工程限制；他们直接列出 2006/3888/2592 个原子对。论文的“距离对”是**具体原子索引对**，不是 selection 的笛卡尔积。

### 【本模块】

- `features[].mode: all | min | explicit`，默认 `all`。
- `max_pairs` 默认 50000；`all` 展开超过上限时报错，建议 `mode: min`（每个选择对一个最小距离）或缩小选择集。
- `mode: explicit` 逐对读取 `pairs`；端点可以是原子索引或**单原子** selection 名；两端各解析为多个原子会报错。
- `mode: min` 的原子组信息写入 `features/manifest.json` 的 `group_pairs`（`featurize` 完成后生成）；`mode: all` 只写 `pairs_hash` 与 `pairs_count`，避免 manifest 随原子对数量无限膨胀。
- `mode: min` 的两个 selection 必须**不相交**：若共享原子，`i == j` 项会让最小距离恒为 0；构建时会直接报 `ConfigError`。单个选择对的 `|A| × |B|` 也设有 1,000,000 的上限，超过时缩小选择集或增大 `input.stride`。
- `kcenters` 用 O(N) 内存的贪心最远点实现（只维护 `min_sq_dist`/`nearest`），不会分配 `(N, k, dim)` 立方体。

### 内存与规模（24 µs 级数据）

- `featurize` 会把每个块在所有轨迹上的结果先累积在内存里再落盘（分块计算只限制单块大小），所以内存随「总帧数 × 特征数」增长。
- 后端可能把特征矩阵复制/转换为 `float64`（例如 tICA/聚类），峰值内存约为磁盘上 `float32` 特征的 2 倍。
- 对几十 µs 级数据：优先缩小 selection、增大 `input.stride`、使用 `mode: min`，并在有足够 RAM 的机器上运行；必要时先用截短数据集做验证。

### 检查 / 处理

1. 先估算 `all` 的展开对数：`|A| × |B|`；接近或超过 50000 时改用 `min`。
2. 需要精确复现论文的原子对时，用 `mode: explicit` + 原子索引列表；先用 `topology.select(...)` 导出索引。
3. 报错信息会给出展开对数与建议；按提示缩小 selection 或改 `mode`。
4. `explicit` 的索引是 0-based，且必须与拓扑原子顺序一致；换拓扑后要重新生成。

---

## 10. 快速排查表

| 症状 | 最可能原因 | 先查什么 | 处理 |
|---|---|---|---|
| `features` 报 `selected no atoms` | selection 写错 / 残基名不符 | 拓扑里的 `resname/resid/chainid` | 修正 selection；先用 `topology.select` 试 |
| `expanded to N pairs, above max_pairs` | `mode: all` 组合爆炸 | `manifest.json` 的列数 | 改 `mode: min` 或缩小选择集 |
| ITS 不平台 | lag 太短 / 采样不足 | `validate/its_grid.csv` | 增大 lag；补轨迹；做截短检查 |
| C-K 区间全 `NaN` | 只有一条轨迹或 `bootstrap: 0` | `validate/ck.csv` | 补轨迹；设 `bootstrap > 0` |
| `n_states_connected` 远小于微态数 | 大量吸收态/采样伪影 | `msm/meta.json` | 补采样；减微态；用 `connectivity: error` 复核 |
| PCCA+ 报某行无法归一化 | 宏观态退化的转移行 | `macro/coarse_tpm.npy` | 减宏观态数；检查微态连通性 |
| `tpt.source` / `sink` 越界 | 索引与宏观态数不匹配 | `macro/meta.json` | 改 `source/sink` 到 `0..n-1` |
| `bias_factor <= 1` 被拒 | WT-MetaD 的 γ 写错 | CLI 参数 | γ > 1；普通 MetaD 用 `--bias-factor` 不传 |
| ESS 很低 | 重加权偏差大 | `effective_sample_size.json` | 延长采样；缩小 CV 范围；不要解释细节 |
| 距离特征跳变 | 轨迹未做 PBC/whole/nojump | 轨迹可视化 | 先跑 `pdb-md md pbc`，用 `_5center.xtc` |

---

## 11. 本模块明确不做的事

- 不产生 MD 轨迹，不做自适应采样闭环。
- 不修复 PBC，不判断 `pbc_state` 是否真实。
- 不提供笛卡尔坐标特征（DRIDFeaturizer 不可逐字复现）。
- 不实现 MSMBuilder 原始 GMRQ 估计器，GMRQ 只是近似排序工具。
- 不自动选择宏观态数的“生物学最优值”；`null` 时的特征值间隙估计只是启发式。
- 不把论文参数当默认值；论文参数必须逐体系重新验证。

相关文档：[`00-methodology.md`](00-methodology.md) · [`01-thesis-evidence.md`](01-thesis-evidence.md) · [`02-reproduce.md`](02-reproduce.md)
