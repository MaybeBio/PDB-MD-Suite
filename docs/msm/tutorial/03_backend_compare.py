#!/usr/bin/env python3
"""同一份 dtrajs，比较 deeptime / PyEMMA / MSMBuilder 的 MSM 估计。

输入可以是：
  * 一个 `pdb-md msm` 运行目录（读取 cluster/dtrajs.npy）
  * 一个 .npy 文件（object array、2D int 或 1D int 均可）

用法：
    python docs/msm/tutorial/03_backend_compare.py --run runs/msm_demo --lag 10
    python docs/msm/tutorial/03_backend_compare.py --dtrajs dtrajs.npy --lag 10

未安装的后端会自动跳过；至少需要一个可用后端。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np


def load_dtrajs(path: Path) -> list[np.ndarray]:
    data = np.load(str(path), allow_pickle=True)
    if data.dtype == object:
        return [np.asarray(x, dtype=np.int64) for x in data]
    if data.ndim == 2:
        return [np.asarray(row, dtype=np.int64) for row in data]
    if data.ndim == 1:
        return [np.asarray(data, dtype=np.int64)]
    raise SystemExit(f"无法识别的 dtrajs 形状: {data.shape}")


def resolve_path(args) -> Path:
    if args.dtrajs:
        return args.dtrajs
    if args.run:
        path = args.run / "cluster" / "dtrajs.npy"
        if path.is_file():
            return path
        raise SystemExit(f"{path} 不存在；先运行 pdb-md msm 的 cluster 阶段")
    raise SystemExit("需要 --run 或 --dtrajs")


def collect_backends() -> list:
    backends = []
    try:
        from pdb_md.msm.backends.deeptime_backend import DeeptimeBackend

        backends.append(("deeptime", DeeptimeBackend()))
    except Exception as exc:  # noqa: BLE001
        print(f"deeptime: 不可用 ({exc})")

    try:
        from pdb_md.msm.backends.pyemma_backend import PyEMMABackend

        backends.append(("pyemma", PyEMMABackend()))
    except Exception as exc:  # noqa: BLE001
        print(f"pyemma: 不可用 ({exc})")

    try:
        from pdb_md.msm.backends.msmbuilder_backend import MSMBuilderBackend

        backends.append(("msmbuilder", MSMBuilderBackend()))
    except Exception as exc:  # noqa: BLE001
        print(f"msmbuilder: 不可用 ({exc})")

    return backends


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, help="pdb-md msm 运行目录")
    parser.add_argument("--dtrajs", type=Path, help="dtrajs .npy")
    parser.add_argument("--lag", type=int, default=10)
    parser.add_argument("--out", type=Path, default=Path("backend_compare"))
    args = parser.parse_args()

    dtrajs = load_dtrajs(resolve_path(args))
    n_states = max(int(d.max()) for d in dtrajs if d.size) + 1
    print(f"dtrajs: {len(dtrajs)} 条，{sum(d.size for d in dtrajs)} 帧，{n_states} 个状态")

    results = {}
    for name, backend in collect_backends():
        try:
            tm = backend.msm(dtrajs, args.lag, reversible=True)
            pi = np.asarray(backend.stationary_distribution(tm.tpm))
            its = np.asarray(backend.its(dtrajs, [args.lag], n_eigs=min(4, n_states)))
            slowest = float(its[0, 1]) if its.shape[1] > 1 else float("nan")
            results[name] = {
                "tpm": np.asarray(tm.tpm),
                "eigenvalues": np.sort(np.real(np.asarray(tm.eigenvalues)))[::-1],
                "stationary": pi,
                "slowest_timescale": slowest,
            }
            print(f"{name}: ok")
        except Exception as exc:  # noqa: BLE001
            print(f"{name}: 跳过 ({exc})")

    if not results:
        raise SystemExit("没有可用的后端。先安装 deeptime：pip install \"pdb-md[msm]\"")

    baseline_name = "deeptime" if "deeptime" in results else next(iter(results))
    baseline = results[baseline_name]
    print(f"\nbaseline = {baseline_name}")

    rows = []
    for name, result in results.items():
        if name == baseline_name:
            continue
        tpm_diff = float(np.max(np.abs(result["tpm"] - baseline["tpm"])))
        eig_len = min(len(result["eigenvalues"]), len(baseline["eigenvalues"]))
        eig_diff = float(
            np.max(
                np.abs(
                    result["eigenvalues"][:eig_len]
                    - baseline["eigenvalues"][:eig_len]
                )
            )
        )
        pi_diff = float(np.max(np.abs(result["stationary"] - baseline["stationary"])))
        slow = result["slowest_timescale"]
        slow_base = baseline["slowest_timescale"]
        slow_rel = (
            abs(slow - slow_base) / slow_base
            if np.isfinite(slow) and np.isfinite(slow_base) and slow_base
            else float("nan")
        )
        rows.append(
            {
                "engine": name,
                "tpm_max_abs_diff": tpm_diff,
                "eigenvalue_max_abs_diff": eig_diff,
                "stationary_max_abs_diff": pi_diff,
                "slowest_timescale_rel_diff": slow_rel,
            }
        )

    print(
        f"{'engine':<12}{'TPM':>12}{'eigen':>12}{'pi':>12}{'slowest':>12}"
    )
    for row in rows:
        print(
            f"{row['engine']:<12}"
            f"{row['tpm_max_abs_diff']:>12.4g}"
            f"{row['eigenvalue_max_abs_diff']:>12.4g}"
            f"{row['stationary_max_abs_diff']:>12.4g}"
            f"{row['slowest_timescale_rel_diff']:>12.4g}"
        )
    if not rows:
        print("只有一个后端可用，无法做跨实现对比。")

    args.out.mkdir(parents=True, exist_ok=True)
    payload = {
        "lag": args.lag,
        "n_trajectories": len(dtrajs),
        "n_frames": int(sum(d.size for d in dtrajs)),
        "n_states": n_states,
        "baseline": baseline_name,
        "available": sorted(results),
        "comparisons": rows,
    }
    (args.out / "compare.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )
    print(f"\n结果写入 {args.out / 'compare.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
