# Preparar el entorno de desarrollo

Pasos para trabajar en el proyecto desde un equipo nuevo (Windows o Linux, p. ej. Arch).

## 1. Clonar

```sh
git clone https://github.com/IzanFarreny47/mr.bot.git mister_bot
cd mister_bot
```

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

## 3. Secretos y configuración

Copiar `.env.example` a `.env` y rellenarlo. `.env` no se sube nunca al repo.

## 4. Ramas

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
