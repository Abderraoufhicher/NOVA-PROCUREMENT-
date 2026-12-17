import os, subprocess, sys, tempfile

def test_alembic_single_head_up_down():
    backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    db = os.path.join(tempfile.mkdtemp(), "mig.db")
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db}"}
    heads = subprocess.run([sys.executable, "-m", "alembic", "heads"],
                           cwd=backend, env=env, capture_output=True, text=True)
    assert heads.returncode == 0, heads.stderr
    assert len([l for l in heads.stdout.splitlines() if l.strip()]) == 1, heads.stdout
    for cmd in (["upgrade", "head"], ["downgrade", "base"], ["upgrade", "head"]):
        r = subprocess.run([sys.executable, "-m", "alembic", *cmd],
                           cwd=backend, env=env, capture_output=True, text=True)
        assert r.returncode == 0, (cmd, r.stdout, r.stderr)
