# Preparar el entorno de desarrollo

Pasos para trabajar en el proyecto desde un equipo nuevo (Windows o Linux, p. ej. Arch).

## 1. Clonar y activar los hooks de git

```sh
git clone <url-del-repo>
cd mister_bot
git config core.hooksPath .githooks
```

Git no activa los hooks de un repo por sí solo (por seguridad), así que este paso hay que hacerlo en cada clon. Los hooks de `.githooks/` mantienen actualizado el índice de graphify tras cada commit, merge o checkout.

## 2. Entorno virtual de Python (≥ 3.11)

Windows (PowerShell):

```powershell
python -m venv .venv
Set-ExecutionPolicy RemoteSigned -Scope CurrentUser   # solo la primera vez
.venv\Scripts\activate
```

Linux / macOS:

```sh
python -m venv .venv
source .venv/bin/activate
```

Con el entorno activado, instalar el proyecto y las herramientas de desarrollo (`pytest`, `ruff`):

```sh
pip install -e ".[dev]"
```

Comprobar que todo está bien:

```sh
ruff check .
ruff format --check .
pytest
```

## 3. graphify (opcional)

Índice del código para Claude Code. Necesita Node.js:

```sh
npm install -g graphify-ts
```

Si no está instalado, los hooks no hacen nada y no dan error.

## 4. Secretos y configuración

Copiar `.env.example` a `.env` y rellenarlo. `.env` no se sube nunca al repo.

## 5. Ramas

`main` está siempre estable y solo recibe fases terminadas. Cada fase se trabaja en su propia rama:

```sh
git checkout main && git pull
git checkout -b fase-1-endpoints
git push -u origin fase-1-endpoints   # para seguir desde el otro equipo
```

Para continuar en el otro equipo:

```sh
git fetch
git checkout fase-1-endpoints
git pull
```

Al terminar la fase:

```sh
git checkout main
git merge --no-ff fase-1-endpoints
git push
git branch -d fase-1-endpoints
git push origin --delete fase-1-endpoints
```
