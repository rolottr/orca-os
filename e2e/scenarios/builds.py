from core import emit, terminal

BUN = r"""
test "$(command -v bun)" -ef "$(command -v bunx)"
printf 'const answer: number = 17 * 17; console.log(answer)\n' > demo.ts
test "$(bun run demo.ts)" = 289
printf '{"name":"offline-fixture","scripts":{"proof":"bun run demo.ts"}}\n' > package.json
test "$(bun run proof)" = 289
"""

DEV = r"""
test "$(node -p '17*17')" = 289
pnpm install --offline --ignore-scripts
test "$(pnpm --silent run proof)" = 289
uv venv --offline --python /usr/bin/python3 .venv
python3 - <<'PY'
from zipfile import ZipFile
with ZipFile("demo-1.0-py3-none-any.whl","w") as w:
    w.writestr("demo.py","answer=289")
    w.writestr("demo-1.0.dist-info/METADATA","Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n")
    w.writestr("demo-1.0.dist-info/WHEEL","Wheel-Version: 1.0\nTag: py3-none-any\n")
    w.writestr("demo-1.0.dist-info/RECORD","demo.py,,\n")
PY
uv pip install --offline demo-1.0-py3-none-any.whl
.venv/bin/python -c 'import demo; assert demo.answer == 289'
printf '#include <stdio.h>\nint main(void){puts("289");}\n' > hello.c
gcc hello.c -o c-demo
test "$(./c-demo)" = 289
printf '#include <iostream>\nint main(){std::cout << 289;}\n' > hello.cpp
g++ hello.cpp -o cpp-demo
test "$(./cpp-demo)" = 289
"""

ELECTIVES = {
    "go": """printf 'package main\nimport "fmt"\nfunc main(){fmt.Print(289)}\n' > main.go
test "$(GOPROXY=off go run main.go)" = 289""",
    "java": """echo 'class Proof {public static void main(String[] args){System.out.println(289);}}' >Proof.java
javac Proof.java
test "$(java Proof)" = 289""",
    "rust": """cargo new --offline --vcs none proof
echo 'fn main(){println!("289");}' >proof/src/main.rs
test "$(cargo run --offline --manifest-path proof/Cargo.toml)" = 289""",
    "blood": """unset BLOOD_CPU
blood new hello
cd hello
blood check
blood test
blood run >run.log
blood build
python3 - <<'PY'
from pathlib import Path
import platform,subprocess
found=False
for p in Path('.').rglob('*'):
    if not p.is_file() or p.is_symlink() or p.stat().st_mode & 0o111 == 0: continue
    with p.open('rb') as f:
        if f.read(4)!=b'\\x7fELF': continue
    info=subprocess.check_output(['readelf','-hn',p],text=True)
    assert ('AArch64' if platform.machine()=='aarch64' else 'X86-64') in info
    result=subprocess.check_output([p.absolute()],timeout=30).strip()
    if b'hello' in result.lower() and result in Path('run.log').read_bytes():
        found=True
        break
assert found
PY"""
}


def builds(wt, profile):
    scripts = [("bun", BUN), ("developer", DEV)] if profile["preset"] == "developer" else []
    for name, script in scripts + [(n, ELECTIVES[n]) for n in profile["languages"]]:
        terminal(wt, script, 900)
        emit("build", tool=name)
