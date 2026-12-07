import hashlib, sys, subprocess, os
from pathlib import Path
root=Path(__file__).resolve().parents[1]
req=root/('requirements-postgres.txt' if os.getenv('DATABASE_URL') else 'requirements.txt')
# Always install optional postgres if requested in .env, even if shell variable is unset.
try:
    from dotenv import dotenv_values
    if dotenv_values(root/'.env').get('DATABASE_URL'): req=root/'requirements-postgres.txt'
except ImportError:
    if (root/'.env').exists() and any(line.startswith('DATABASE_URL=') and line.split('=',1)[1].strip() for line in (root/'.env').read_text().splitlines()): req=root/'requirements-postgres.txt'
key=hashlib.sha256((root/'requirements.txt').read_bytes()+req.read_bytes()+sys.version.encode()).hexdigest()
stamp=Path(sys.prefix)/'.aidlc-dependency-stamp'
if stamp.exists() and stamp.read_text()==key:
    print('Python dependency cache hit')
else:
    subprocess.check_call([sys.executable,'-m','pip','install','-r',str(req)],cwd=root)
    stamp.write_text(key)
