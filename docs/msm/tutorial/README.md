# MSM 上手教程：从已知答案到真实体系

这份教程回答三个问题：

1. 怎么快速学会构建一个 MSM；
2. 怎么判断 deeptime / PyEMMA / MSMBuilder 这些工具是否“算对了”；
3. 怎么在这些工具的基础上做优化。

结论先说：**工具文档学操作，学位论文定科学选择**。论文告诉你在这个体系上特征怎么选、lag / 微态 / 宏态怎么定、怎么验证；工具文档告诉你 API、文件格式和默认值。不要拿论文里 24 µs 数据调出来的 2006 个距离对、500 个微态、20 ns lag 直接套到自己的体系。

另外，**第一次不要直接复现 24 µs 的博士论文**。成本太高，跑完也未必知道哪一步错了。按下面的阶梯来。

---

## 1. 六级阶梯

### 第 1 步：把现有模块的产物看懂（半天）

用 `pdb-md msm` 跑一遍 toy 示例，逐个打开产物：

```bash
pdb-md msm init -o msm.yaml
pdb-md msm doctor msm.yaml
pdb-md msm run msm.yaml --dry-run
pdb-md msm run msm.yaml
pdb-md msm report msm.yaml --config msm.yaml   # 若使用 report 别名
```

要看的文件：

| 文件 | 对应 MSM 的哪一步 |
|---|---|
| `features/manifest.json` | 特征化：选了哪些选择集、距离对、原子对 |
| `features/time_meta.json` | 帧间隔、stride 后的有效 dt、每条轨迹帧数 |
| `tica/projection.npy` | tICA 降维后的慢坐标 |
| `cluster/dtrajs.npy` | 微态分配 |
| `msm/tpm.npy` | 转移概率矩阵 |
| `msm/its.csv` | 隐含时间尺度曲线（选 lag） |
| `validate/gmrq.csv` | GMRQ 交叉验证（选超参） |
| `validate/ck.csv` | Chapman–Kolmogorov 检验 |
| `macro/memberships.npy` | PCCA+ 宏态归属 |
| `tpt/pathways.json` | 宏态之间的主要路径 |
| `report/report.md` | 汇总与图 |

目的是“知道每个文件是什么”，不是跑通。

### 第 2 步：合成一个已知答案的 Markov 链（1 天）

```bash
python docs/msm/tutorial/01_synthetic_chain.py
```

它构造一个三态、可逆、已知平稳分布的转移矩阵，采样若干条轨迹，用 deeptime 重新估计，并打印真值 vs 估计值的 TPM、特征值、平稳分布、MFPT、ITS。**这是检验工具是否合理最快、最硬的方法**：真值已知，谁偏了立刻看得出来。

### 第 3 步：标准 benchmark（1–2 天）

丙氨酸二肽（alanine dipeptide）是最常用的 MSM 教学体系。deeptime 和 PyEMMA 的教程都基于它。

```bash
# 需要你自己准备 topology + trajectory，脚本不内置数据
python docs/msm/tutorial/02_alanine_dipeptide.py --top ala2.pdb --traj ala2.xtc --lag 10
```

脚本会走完整流程：phi/psi 特征 → tICA → KMeans → MSM → ITS/CK → PCCA → FES。

### 第 4 步：同一份 dtrajs 喂三个后端（1 天）

```bash
python docs/msm/tutorial/03_backend_compare.py --run runs/msm_demo --lag 10
```

固定特征和聚类结果，只换 deeptime / PyEMMA / MSMBuilder，比较 TPM、特征值、平稳分布、最慢时间尺度。差异应该能解释为：reversible 估计器、连通性裁剪、稀疏化、聚类初始化。解释不了的差异就是你要警惕的。

没装的后端会自动跳过，不会报错。

### 第 5 步：再上真实体系（3–5 天）

用你自己的 DNA/锌指轨迹，或选一篇论文复现一张图（ITS、CK 或 FES）。论文选择建议：

- **王灵燕 2022**：理论 + 参数网格 + GMRQ + C-K + PCCA+ + TPT 最完整，当方法参考。
- **宋开元 2023**：split–lump 流程最清楚，四组距离特征（1200/1152/807/13）可以直接照结构。
- 田佳琪、林梦娜、郝志强、崔晓晨：当应用对照。

论文参数是体系特定的。复现时把它们当“初始猜测”，最终仍要用 ITS/GMRQ/CK 在自己的数据上重选。

### 第 6 步：收敛性与优化（持续）

- 按 50/60/…/100 ns 子采样，看 ITS/FES 是否稳定；
- 做 bootstrap / block cross-validation；
- 用 `validate` 网格做模型选择；
- profile featurize / cluster，按需 stride、减少特征、并行。

---

## 2. 怎么判断“工具是否合理”

不要用“能跑通”当标准，用这四条：

1. **已知答案恢复**：合成链的 TPM、特征值、MFPT 与真值在容差内一致。
2. **跨实现一致**：同一 dtrajs 下三个库的 TPM/特征值差异可解释。
3. **自洽性**：行随机、细致平衡、stationary 与 TPM 一致、ITS 平台、CK 在误差内、PCCA 宏态内部转移快于宏态间。
4. **敏感性**：改 lag / 微态数 / 特征后结论是否稳定。不稳定的结论不能信。

对应的检查：

```text
TPM 行和 ≈ 1
πP = π
ITS 在所选 lag 之后趋于平台
C-K: MSM 预测 ≈ 原始轨迹统计（在置信区间内）
PCCA: 宏态内转移 >> 宏态间转移
```

---

## 3. 怎么优化现有工具

- **最大杠杆是特征选择，不是算法**。用体系相关的距离对/接触，不要 all-pairs；先用少量关键坐标，再逐步加。
- **性能**：featurize 写 per-trajectory 或 memmap；float32 贯穿；K-centers 已经是 O(N)；距离计算并行；必要时 stride。
- **模型选择**：`validate` 网格先粗后细（successive halving），GMRQ + VAMP-2 双评分，lag 由 ITS 定、微态由 GMRQ 定、宏态由特征值间隙/CK 定。
- **统计**：bootstrap、block cross-validation、报告置信区间；不要只报一个点估计。
- **大规模**：OOM / VAMPnet 可以作为 v2，但先把 MSM 基线跑通，否则不知道深度模型有没有真的更好。

---

## 4. 两个现实提醒

- MSMBuilder 3.8 / PyEMMA 2.5.7 基本停更，装不进 Python 3.14。日常用 deeptime；旧库只用来复现论文数字。
- 本仓库的 PyEMMA / MSMBuilder 后端是按参考源码写的，但在开发环境里没有实际执行过（测试里跳过）。正式使用前，先在装好它们的 Python 3.10/3.11 环境里跑一遍 smoke。

---

## 5. 脚本列表

| 脚本 | 依赖 | 作用 |
|---|---|---|
| `01_synthetic_chain.py` | numpy + deeptime（matplotlib 可选） | 已知答案的三态链，检验 TPM/特征值/π/MFPT/ITS |
| `02_alanine_dipeptide.py` | mdtraj + deeptime（matplotlib 可选） | 标准二肽完整流程，需要自备 topology/trajectory |
| `03_backend_compare.py` | deeptime；PyEMMA/MSMBuilder 可选 | 同一份 dtrajs 三个后端对比 |

运行前：

```bash
pip install "pdb-md[msm]"
```

`01` 不依赖 mdtraj；`02` 需要你提供数据；`03` 会自动跳过未安装的后端。
