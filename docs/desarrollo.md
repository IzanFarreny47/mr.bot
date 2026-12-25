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

`main` está siempre estable: es lo que ejecutan las copias en marcha. Cada cambio va en su rama
corta, y se fusiona cuando pasan `ruff` y `pytest`:

```sh
git checkout main && git pull
git checkout -b mi-cambio
```
