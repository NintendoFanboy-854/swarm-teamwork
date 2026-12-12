# Python Environment Discovery and Mirror Guidance

Read this guide in Block A and Block B Scoping whenever a project uses Python or runs Python tooling. Never stop at checking `PATH`, and never automatically install a Python runtime or package manager without user approval.

## 1. Discover Environments Without `conda init`

Many installations of `conda`, `mamba`, `micromamba`, `miniforge`, or `anaconda` skip `conda init`. In those shells, `conda` is absent from `PATH` even when named virtual environments exist on disk.

Inspect the machine with read access only in this order during Block A:

1. **Environment variables and `PATH`**: Check `CONDA_EXE`, `MAMBA_EXE`, `CONDA_PREFIX`, `VIRTUAL_ENV`, and `PATH` for `conda`, `mamba`, `micromamba`, `uv`, `poetry`, `pipenv`, and `python`/`python3`.
2. **Conda registry**: Read `~/.conda/environments.txt` (Windows: `%USERPROFILE%\.conda\environments.txt`) to find registered environments even when `conda` is not on `PATH`.
3. **Standard uninitialized install paths**:
   - **Windows**: Check `%USERPROFILE%`, `%LOCALAPPDATA%`, and `%ProgramData%` under `miniconda3`, `anaconda3`, `miniforge3`, and `mambaforge` for `condabin\conda.bat`, `Scripts\conda.exe`, `Library\bin\mamba.exe`, and `envs\`.
   - **POSIX**: Check `~/miniconda3`, `~/anaconda3`, `~/miniforge3`, `~/mambaforge`, `~/micromamba`, `/opt/conda`, `/opt/miniconda3`, and `/opt/homebrew/Caskroom/miniforge/base` for `condabin/conda`, `bin/conda`, `bin/mamba`, `bin/micromamba`, and `envs/`.
4. **Other managers and workspace environments**: Check `uv` (`uv python list` and `.venv`), `poetry` (`poetry env list --full-path`), `pipenv` (`pipenv --venv`), and local `.venv` or `venv` directories.

Collect `base` and every named environment (manager, name, and path) before Block B Scoping. Run commands directly through the discovered binary so shells without `conda init` work cleanly: `<conda> run -n <env> --no-capture-output <cmd>`, `uv run <cmd>`, `poetry run <cmd>`, or the direct Python binary inside `.venv`.

## 2. Scoping Interview for Environment Choice

Present all discovered managers and named environments via `ask_question`:

1. Put `(Recommended)` first. Prefer an existing project `.venv` or a dedicated named environment over modifying `base` when packages must be installed.
2. List `base`, every custom named environment, an option to create a new isolated environment, and the plain escape option per [comm-core.md](./comm-core.md).
3. If no Python runtime is found, report every checked path and ask whether to use a custom path or approve an installation.

## 3. Conditional Mainland China Package Mirror Guidance

Offer mirror switching ONLY when all three conditions hold:

1. The task must install Python packages (`pip`, `uv`, `conda`, or `mamba`).
2. No working mirror is configured in `pip.ini`, `pip.conf`, `~/.condarc`, or `PIP_INDEX_URL`.
3. **Live IP geolocation** confirms Mainland China egress:
   - Run a lightweight read check (2 to 3 second timeout, when network is permitted) against `https://www.cloudflare.com/cdn-cgi/trace` (`loc=CN`) or `https://ipinfo.io/country` (`CN`).
   - Only ISO code `CN` counts as Mainland China. Codes `MO`, `HK`, `TW`, `SG`, and all other regions must NOT trigger mirror prompts.
   - Never assume Mainland China from timezone (`UTC+8`, `Asia/Shanghai`) or OS locale (`zh-CN`).
   - If geolocation is blocked by policy, do not guess. Offer a mirror only if a `HEAD` probe to `https://pypi.org/simple/` or an install fails or times out.

When triggered, explain in one plain sentence that a domestic university mirror fetches the exact same packages from nearby servers so installs avoid timeouts without altering project code. Offer via `ask_question`:

- `(Recommended)` CERNET aggregated mirror (`https://mirrors.cernet.edu.cn/`), with Tsinghua TUNA (`https://mirrors.tuna.tsinghua.edu.cn/`) or USTC (`https://mirrors.ustc.edu.cn/`) as fallbacks.
- Keep current official sources or existing mirror config untouched.
- Plain escape option in the user's language (for example `"我不懂镜像源是什么，按你的推荐帮我配置"`).

Apply mirror choices via command flags or process variables so global configs stay untouched unless the user asks for a permanent edit. Use `-i` or `PIP_INDEX_URL` for `pip`, and `--default-index` or `UV_DEFAULT_INDEX` for `uv`. For `conda` or `mamba`, use `-c` flags or `CONDARC` pointing to CERNET `main`, `r`, `msys2`, and `conda-forge`. Record the chosen environment and mirror flags in `DECISIONS.md`.
