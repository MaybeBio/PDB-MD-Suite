"""Optional Markov state model (MSM) construction and validation.

The package and its ``cli`` module are deliberately free of heavy optional
dependencies (deeptime, mdtraj, ...) so that ``pdb-md msm --help`` works on a
core install.  Import those packages only inside the code paths that need
them.
"""
