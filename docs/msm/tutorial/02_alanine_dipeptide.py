#!/usr/bin/env python3
"""丙氨酸二肽的标准 MSM 流程。

脚本不内置轨迹。请自备 topology 与 trajectory（XTC/DCD/NC 等均可），
例如 deeptime / PyEMMA 教程里的 ala2 数据，或你自己跑的一段。

用法：
    python docs/msm/tutorial/02_alanine_dipeptide.py \
        --top ala2.pdb --traj ala2.xtc --lag 10

流程：phi/psi 特征 -> tICA -> KMeans -> MSM -> ITS -> PCCA -> FES。
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

import numpy as np


def featurize(paths, top):
    import mdtraj as md

    features = []
    frames = []
    for path in paths:
        traj = md.load(str(path), top=str(top))
        phi = md.compute_phi(traj)[1]
        psi = md.compute_psi(traj)[1]
        features.append(np.concatenate([phi, psi], axis=1).astype(np.float32))
        frames.append(traj.n_frames)
        print(f"loaded {path}: {traj.n_frames} frames, {traj.n_atoms} atoms")
    return features, frames


def split_rows(array: np.ndarray, frames) -> list[np.ndarray]:
    pieces = []
    start = 0
    for count in frames:
        pieces.append(array[start:start + count])
        start += count
    return pieces


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top", type=Path, help="topology (pdb/gro/...)")
    parser.add_argument(
        "--traj", type=Path, action="append", help="trajectory; repeatable"
    )
    parser.add_argument("--lag", type=int, default=10, help="MSM lag in frames")
    parser.add_argument("--tica-lag", type=int, default=10)
    parser.add_argument("--dim", type=int, default=2)
    parser.add_argument("--n-microstates", type=int, default=100)
    parser.add_argument("--temperature", type=float, default=310.0)
    parser.add_argument("--out", type=Path, default=Path("alanine_msm"))
    args = parser.parse_args()

    if not args.top or not args.traj:
        print(__doc__)
        print("缺少 --top 或 --traj。示例：")
        print(
            "  python docs/msm/tutorial/02_alanine_dipeptide.py "
            "--top ala2.pdb --traj ala2.xtc --lag 10"
        )
        return 2

    try:
        from deeptime.clustering import KMeans
        from deeptime.decomposition import TICA
        from deeptime.markov import TransitionCountEstimator
        from deeptime.markov.msm import MaximumLikelihoodMSM
        from deeptime.markov.tools.analysis import timescales
        from deeptime.markov import pcca
    except ImportError:
        raise SystemExit('需要 deeptime：pip install "pdb-md[msm]"')

    args.out.mkdir(parents=True, exist_ok=True)

    features, frames = featurize(args.traj, args.top)
    total = sum(frames)

    tica = TICA(lagtime=args.tica_lag, dim=args.dim).fit(features)
    projection = np.concatenate(
        [np.asarray(tica.transform(x)) for x in features], axis=0
    )
    np.save(args.out / "projection.npy", projection)
    print(f"tICA projection: {projection.shape}")

    kmeans = KMeans(n_clusters=args.n_microstates, fixed_seed=True).fit(projection)
    labels = np.asarray(kmeans.transform(projection), dtype=np.int64)
    centers = np.asarray(kmeans.fetch_model().cluster_centers)
    np.save(args.out / "centers.npy", centers)
    dtrajs = split_rows(labels, frames)

    labels_obj = np.empty(len(dtrajs), dtype=object)
    for i, traj in enumerate(dtrajs):
        labels_obj[i] = traj
    np.save(args.out / "dtrajs.npy", labels_obj, allow_pickle=True)
    print(f"microstates: {args.n_microstates}, frames: {total}")

    counts = TransitionCountEstimator(
        lagtime=args.lag, count_mode="sliding"
    ).fit_fetch(dtrajs)
    msm = MaximumLikelihoodMSM(reversible=True).fit_fetch(counts)
    tpm = np.asarray(msm.transition_matrix)
    np.save(args.out / "tpm.npy", tpm)
    print(f"MSM: {tpm.shape[0]} states, lag {args.lag}")

    max_lag = max(2, min(100, total // 10))
    lag_grid = [x for x in (1, 2, 5, 10, 20, 50) if x <= max_lag]
    rows = []
    for lag in lag_grid:
        try:
            T = np.asarray(
                MaximumLikelihoodMSM(reversible=True)
                .fit_fetch(
                    TransitionCountEstimator(
                        lagtime=lag, count_mode="sliding"
                    ).fit_fetch(dtrajs)
                )
                .transition_matrix
            )
            ts = np.asarray(timescales(T, tau=lag, k=4))
            rows.append([lag] + [float(x) for x in ts[1:]])
        except Exception as exc:  # noqa: BLE001 - tutorial: report and continue
            print(f"lag {lag}: skipped ({exc})")
    with (args.out / "its.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["lag_frames", "timescale_1", "timescale_2", "timescale_3"])
        writer.writerows(rows)
    print(f"ITS rows: {len(rows)}")

    memberships = np.asarray(pcca(tpm, min(4, tpm.shape[0])).memberships)
    np.save(args.out / "memberships.npy", memberships)
    pi = np.asarray(msm.stationary_distribution)
    np.save(args.out / "stationary.npy", pi)

    weight = pi[labels]
    phi = np.concatenate([x[:, 0] for x in features])
    psi = np.concatenate([x[:, 1] for x in features])
    hist, phi_edges, psi_edges = np.histogram2d(
        phi, psi, bins=60, weights=weight, density=True
    )
    with np.errstate(divide="ignore"):
        fes = -0.00831446261815324 * args.temperature * np.log(hist)
    fes[~np.isfinite(fes)] = np.nan
    np.savez(
        args.out / "fes.npz",
        fes=fes,
        phi_edges=phi_edges,
        psi_edges=psi_edges,
    )
    print(f"FES: {fes.shape}")

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib 未安装，跳过作图")
        return 0

    if rows:
        data = np.asarray(rows)
        fig, ax = plt.subplots(figsize=(4.5, 3.2))
        for column in range(1, data.shape[1]):
            ax.plot(data[:, 0], data[:, column], marker="o", label=f"t{column}")
        ax.set_xlabel("lag (frames)")
        ax.set_ylabel("implied timescale")
        ax.set_yscale("log")
        ax.legend()
        fig.tight_layout()
        fig.savefig(args.out / "its.png", dpi=150)

    fig, ax = plt.subplots(figsize=(4.8, 4.0))
    mesh = ax.pcolormesh(phi_edges, psi_edges, fes.T, shading="auto", cmap="viridis")
    ax.set_xlabel("phi (rad)")
    ax.set_ylabel("psi (rad)")
    ax.set_title("free energy (kJ/mol)")
    fig.colorbar(mesh, ax=ax)
    fig.tight_layout()
    fig.savefig(args.out / "fes.png", dpi=150)

    fig, ax = plt.subplots(figsize=(4.8, 4.0))
    image = ax.imshow(tpm, cmap="magma", vmin=0, vmax=max(tpm.max(), 1e-12))
    ax.set_title("transition matrix")
    fig.colorbar(image, ax=ax)
    fig.tight_layout()
    fig.savefig(args.out / "tpm.png", dpi=150)

    print(f"done: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
