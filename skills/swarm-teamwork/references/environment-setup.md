# Python Environment Discovery and Mirror Guidance

Follow this guide during Phase 0 and Phase 1 whenever a project uses Python or runs Python tooling.

Never stop at checking `PATH`, and never automatically download or install a new Python runtime or package manager without explicit user approval.

## 1. Discover Virtual Environments Without Requiring `conda init`

Many users install `conda`, `mamba`, `micromamba`, `miniforge`, or `anaconda` without running `conda init`. In those shells, `conda` does not appear on `PATH` even when named virtual environments already exist on disk.

Inspect the machine read-only in this order during Phase 0:

1. **Environment variables and `PATH`**: Check `CONDA_EXE`, `MAMBA_EXE`, `CONDA_PREFIX`, `VIRTUAL_ENV`, and `PATH` for `conda`, `mamba`, `micromamba`, `uv`, `poetry`, `pipenv`, and `python`/`python3`.
2. **Conda environment registry**: Read `~/.conda/environments.txt` (on Windows: `%USERPROFILE%\.conda\environments.txt`) to discover registered environment directories even when `conda` is absent from `PATH`.
3. **Standard uninitialized install locations**:
   - **Windows**: Check `%USERPROFILE%\miniconda3`, `%USERPROFILE%\anaconda3`, `%USERPROFILE%\miniforge3`, `%USERPROFILE%\mambaforge`, `%LOCALAPPDATA%\miniconda3`, `%LOCALAPPDATA%\anaconda3`, `%LOCALAPPDATA%\miniforge3`, `%ProgramData%\miniconda3`, and `%ProgramData%\anaconda3` for `condabin\conda.bat`, `Scripts\conda.exe`, `Library\bin\mamba.exe`, and subdirectories under `envs\`.
   - **POSIX (Linux / macOS)**: Check `~/miniconda3`, `~/anaconda3`, `~/miniforge3`, `~/mambaforge`, `~/micromamba`, `/opt/conda`, `/opt/miniconda3`, and `/opt/homebrew/Caskroom/miniforge/base` for `condabin/conda`, `bin/conda`, `bin/mamba`, `bin/micromamba`, and subdirectories under `envs/`.
4. **Other managers and workspace virtual environments**: Check `uv` (`uv python list` and `.venv`), `poetry` (`poetry env list --full-path`), `pipenv` (`pipenv --venv`), and local `.venv` or `venv` directories in the target workspace.

### Enumerate and Run Without Shell Activation

- Collect `base` and every user-created named virtual environment (recording its manager, name, and path) before starting Phase 1.
- Prefer running commands through the discovered manager binary so shells without `conda init` work reliably:
  - Conda or Mamba: `<discovered-conda> run -n <env-name> --no-capture-output <command>`
  - `uv`: `uv run <command>`
  - `poetry`: `poetry run <command>`
  - Local `venv`: invoke the environment's direct Python executable inside `.venv` or `venv`.

## 2. Phase 1 Environment Selection Interview

Whenever a task involves Python or runs Python tooling, present the discovered managers and named virtual environments to the user via `ask_question`:

1. Put the best-fitting environment first prefixed with `(Recommended)` (for example an existing project `.venv` or a dedicated named virtual environment rather than modifying `base` when packages must be installed).
2. List every discovered named virtual environment (including `base` and user-created named environments), plus an option to create a new isolated environment when none fit.
3. Include the plain-language escape option in the user's language per [communication-rules.md](./communication-rules.md), such as `"I am not sure; use your recommended default"` (for example `"我不懂这些，按你的推荐直接定"`).
4. If no Python runtime or manager is found anywhere, report the locations checked and ask the user whether to specify a custom path or approve installing a manager. Never download or install one without approval.

## 3. Conditional Mainland China Package Mirror Guidance

Check mirror setup only when **all** of these conditions hold:
- The task needs to install Python packages (`pip`, `uv`, `conda`, `mamba`, etc.).
- The user does not already have a working mirror configured in local config (`pip.ini`, `pip.conf`, `~/.condarc`, or `PIP_INDEX_URL`).
- **Live network verification** confirms Mainland China egress or blocked/slow official repositories:
  1. Run a lightweight read-only IP geolocation check (with a 2 to 3 second timeout, when network access is permitted), such as `https://www.cloudflare.com/cdn-cgi/trace` (checking `loc=CN`) or `https://ipinfo.io/country` (checking `CN`).
  2. **Only** ISO country/region code `CN` counts as Mainland China. Codes such as `MO` (Macau), `HK` (Hong Kong), `TW` (Taiwan), `SG` (Singapore), or other regions must **not** trigger Mainland China mirror prompts.
  3. **Never** use system timezone (`UTC+8`, `Asia/Shanghai`) or OS locale (`zh-CN`) to assume Mainland China, because users in Macau, Hong Kong, Taiwan, Singapore, overseas regions, or behind non-CN proxies share those settings while having direct access to official sources.
  4. If IP geolocation cannot be reached or is blocked by policy, do not guess; only offer mirror switching if a quick `HEAD` probe to `https://pypi.org/simple/` or an actual install fails or times out.

### Asking the User in Phase 1

When triggered, ask via `ask_question`:

1. **Explain in one plain sentence first**: Explain that a domestic university mirror downloads the exact same Python packages from nearby servers in China so installs finish faster and avoid network timeouts, without changing project code.
2. **Offer clear choices**:
   - `(Recommended)` Use an education-network aggregated mirror covering both `pip` and `conda`: CERNET aggregated mirror (`https://mirrors.cernet.edu.cn/`), with Tsinghua TUNA (`https://mirrors.tuna.tsinghua.edu.cn/`) or USTC (`https://mirrors.ustc.edu.cn/`) as fallbacks.
   - Keep current official sources or existing local mirror configuration untouched.
   - Plain-language escape option in the user's language, such as `"I do not know what mirror switching is; apply your recommended setup"` (for example `"我不懂镜像源是什么，按你的推荐帮我配置"`).

### Non-Destructive Application and Logging

If the user picks the recommended mirror or the plain-language escape option:

- Prefer per-command flags or process environment variables so existing user configs are never silently overwritten:
  - `pip`: `-i https://mirrors.cernet.edu.cn/pypi/web/simple` or `PIP_INDEX_URL=https://mirrors.cernet.edu.cn/pypi/web/simple`
  - `uv`: `--default-index https://mirrors.cernet.edu.cn/pypi/web/simple` or `UV_DEFAULT_INDEX=https://mirrors.cernet.edu.cn/pypi/web/simple`
  - `conda` / `mamba`: use per-command `-c` mirror flags or a project-scoped config file via `CONDARC` pointing to `https://mirrors.cernet.edu.cn/anaconda/pkgs/main`, `https://mirrors.cernet.edu.cn/anaconda/pkgs/r`, `https://mirrors.cernet.edu.cn/anaconda/pkgs/msys2`, and `https://mirrors.cernet.edu.cn/anaconda/cloud/conda-forge`.
- If the user already has a working domestic mirror configured, keep it untouched unless the user explicitly asks to switch.
- Only modify global user config files (`pip.ini`/`pip.conf` or `~/.condarc`) if the user explicitly requests a permanent global change.
- Record the selected environment, manager binary, and exact mirror settings in `DECISIONS.md`, and briefly confirm in plain words what was chosen.
