#!/usr/bin/env python3
"""已知答案的三态 Markov 链：用 deeptime 重新估计并对比真值。

这个脚本的目的不是“跑通”，而是回答一个问题：
在真值已知的情况下，MSM 工具能不能把 TPM、特征值、平稳分布、
MFPT 和隐含时间尺度估计回来？

用法：
    python docs/msm/tutorial/01_synthetic_chain.py
    python docs/msm/tutorial/01_synthetic_chain.py --n-traj 200 --n-steps 5000
    python docs/msm/tutorial/01_synthetic_chain.py --strict   # 失败时退出码 1
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np


def build_chain() -> tuple[np.ndarray, np.ndarray]:
    """构造一个三态、可逆、平稳分布非均匀的转移矩阵。"""
    pi = np.array([0.5, 0.3, 0.2], dtype=float)
    n = pi.size
    proposal = np.zeros((n, n), dtype=float)
    for i in range(n):
        proposal[i, (i + 1) % n] = 0.5
        proposal[i, (i - 1) % n] = 0.5

    tpm = np.zeros((n, n), dtype=float)
    for i in range(n):
        for j in range(n):
            if i != j:
                tpm[i, j] = proposal[i, j] * min(1.0, pi[j] / pi[i])
        tpm[i, i] = 1.0 - tpm[i].sum()
    return tpm, pi


def stationary(tpm: np.ndarray) -> np.ndarray:
    values, vectors = np.linalg.eig(tpm.T)
    index = int(np.argmin(np.abs(values - 1.0)))
    pi = np.real(vectors[:, index])
    return pi / pi.sum()


def sample_chain(
    tpm: np.ndarray, n_traj: int, n_steps: int, seed: int
) -> list[np.ndarray]:
    rng = np.random.default_rng(seed)
    n = tpm.shape[0]
    pi = stationary(tpm)
    trajectories = []
    for _ in range(n_traj):
        traj = np.empty(n_steps, dtype=np.int64)
        traj[0] = rng.choice(n, p=pi)
        for t in range(1, n_steps):
            traj[t] = rng.choice(n, p=tpm[traj[t - 1]])
        trajectories.append(traj)
    return trajectories


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n-traj", type=int, default=100)
    parser.add_argument("--n-steps", type=int, default=2000)
    parser.add_argument("--lag", type=int, default=1)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", type=Path, default=Path("synthetic_msm"))
    parser.add_argument(
        "--strict",
        action="store_true",
        help="任一检查超出容差时返回退出码 1（适合 CI）",
    )
    args = parser.parse_args()

    try:
        from deeptime.markov import TransitionCountEstimator
        from deeptime.markov.msm import MaximumLikelihoodMSM
        from deeptime.markov.tools.analysis import mfpt, timescales
    except ImportError:
        raise SystemExit('需要 deeptime：pip install "pdb-md[msm]"')

    tpm_true, pi_true = build_chain()
    trajectories = sample_chain(tpm_true, args.n_traj, args.n_steps, args.seed)

    counts = TransitionCountEstimator(
        lagtime=args.lag, count_mode="sliding"
    ).fit_fetch(trajectories)
    msm = MaximumLikelihoodMSM(reversible=True).fit_fetch(counts)

    tpm_hat = np.asarray(msm.transition_matrix)
    eigs_true = np.sort(np.linalg.eigvals(tpm_true).real)[::-1]
    eigs_hat = np.sort(np.real(msm.eigenvalues()))[::-1]
    pi_hat = np.asarray(msm.stationary_distribution)

    ts_true = np.asarray(timescales(tpm_true, tau=args.lag, k=tpm_true.shape[0]))
    ts_hat = np.asarray(timescales(tpm_hat, tau=args.lag, k=tpm_true.shape[0]))

    n = tpm_true.shape[0]
    mfpt_true = np.zeros((n, n))
    mfpt_hat = np.zeros((n, n))
    for i in range(n):
        for j in range(n):
            if i != j:
                mfpt_true[i, j] = mfpt(tpm_true, target=j, origin=i, tau=args.lag)
                mfpt_hat[i, j] = mfpt(tpm_hat, target=j, origin=i, tau=args.lag)

    checks = [
        ("TPM max |diff|", float(np.max(np.abs(tpm_hat - tpm_true))), 0.05),
        ("stationary max |diff|", float(np.max(np.abs(pi_hat - pi_true))), 0.02),
        ("eigenvalue max |diff|", float(np.max(np.abs(eigs_hat - eigs_true))), 0.03),
        (
            "slowest timescale rel. err",
            float(abs(ts_hat[1] - ts_true[1]) / ts_true[1]),
            0.10,
        ),
        (
            "MFPT max rel. err",
            float(
                np.max(
                    np.abs(mfpt_hat - mfpt_true)[~np.eye(n, dtype=bool)]
                    / mfpt_true[~np.eye(n, dtype=bool)]
                )
            ),
            0.15,
        ),
    ]

    print("三态 Markov 链：真值 vs deeptime 估计")
    print(f"  轨迹 {args.n_traj} × {args.n_steps}，lag {args.lag}，seed {args.seed}")
    print()
    print(f"{'check':<28}{'value':>12}{'tol':>10}  result")
    failed = False
    for name, value, tol in checks:
        ok = value <= tol
        failed = failed or not ok
        print(f"{name:<28}{value:>12.4g}{tol:>10.4g}  {'ok' if ok else 'FAIL'}")

    print()
    print("true TPM")
    print(np.array2string(tpm_true, precision=3, suppress_small=True))
    print("estimated TPM")
    print(np.array2string(tpm_hat, precision=3, suppress_small=True))
    print()
    print("true eigenvalues   ", np.array2string(eigs_true, precision=4))
    print("estimated eigenvalues", np.array2string(eigs_hat, precision=4))
    print("true stationary    ", np.array2string(pi_true, precision=4))
    print("estimated stationary", np.array2string(pi_hat, precision=4))

    args.out.mkdir(parents=True, exist_ok=True)
    payload = {
        "n_traj": args.n_traj,
        "n_steps": args.n_steps,
        "lag": args.lag,
        "seed": args.seed,
        "tpm_true": tpm_true.tolist(),
        "tpm_estimated": tpm_hat.tolist(),
        "stationary_true": pi_true.tolist(),
        "stationary_estimated": pi_hat.tolist(),
        "eigenvalues_true": eigs_true.tolist(),
        "eigenvalues_estimated": eigs_hat.tolist(),
        "timescales_true": ts_true.tolist(),
        "timescales_estimated": ts_hat.tolist(),
        "mfpt_true": mfpt_true.tolist(),
        "mfpt_estimated": mfpt_hat.tolist(),
        "checks": [
            {"name": name, "value": value, "tol": tol, "ok": value <= tol}
            for name, value, tol in checks
        ],
    }
    (args.out / "results.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )
    print(f"\n结果写入 {args.out / 'results.json'}")

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib 未安装，跳过作图")
    else:
        fig, axes = plt.subplots(1, 3, figsize=(12, 3.6))
        for ax, matrix, title in (
            (axes[0], tpm_true, "true TPM"),
            (axes[1], tpm_hat, "estimated TPM"),
        ):
            image = ax.imshow(matrix, cmap="viridis", vmin=0, vmax=1)
            ax.set_title(title)
            ax.set_xlabel("to")
            ax.set_ylabel("from")
            for i in range(n):
                for j in range(n):
                    ax.text(
                        j, i, f"{matrix[i, j]:.2f}",
                        ha="center", va="center", color="white", fontsize=8,
                    )
            fig.colorbar(image, ax=ax, fraction=0.046)
        axes[2].bar(range(n), eigs_true, width=0.4, label="true")
        axes[2].bar(
            np.arange(n) + 0.4, eigs_hat, width=0.4, label="estimated"
        )
        axes[2].set_title("eigenvalues")
        axes[2].legend()
        fig.tight_layout()
        fig.savefig(args.out / "tpm_compare.png", dpi=150)
        print(f"图写入 {args.out / 'tpm_compare.png'}")

    if args.strict and failed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
