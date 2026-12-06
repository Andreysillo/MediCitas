"""Comprueba que un cambio de legibilidad no tocó el comportamiento ni los comentarios de los .py.

Compara cada archivo con su versión en HEAD: mismo árbol sintáctico (ast ignora saltos de línea, sangría y cómo se
parte una cadena en literales adyacentes) y las mismas palabras en los comentarios (se pueden partir, no agregar ni
quitar). Correr desde la raíz del repositorio.

Uso: python .claude/skills/codigo-legible/verificar.py [archivo.py ...]   (sin argumentos: los .py modificados)
"""

import ast
import io
import subprocess
import sys
import tokenize


def palabras_de_comentarios(codigo: str) -> list[str]:
    tokens = tokenize.generate_tokens(io.StringIO(codigo).readline)
    return " ".join(t.string.lstrip("#") for t in tokens if t.type == tokenize.COMMENT).split()


def revisar(antes: str, ahora: str) -> str:
    if ast.dump(ast.parse(antes)) != ast.dump(ast.parse(ahora)):
        return "CAMBIA EL CÓDIGO"
    if palabras_de_comentarios(antes) != palabras_de_comentarios(ahora):
        return "CAMBIAN LOS COMENTARIOS"
    return "ok"


def main(archivos: list[str]) -> int:
    if not archivos:
        diff = ["git", "diff", "--name-only", "HEAD", "--", "*.py"]
        archivos = subprocess.run(diff, capture_output=True, text=True, check=True).stdout.split()
    fallas = 0
    for ruta in archivos:
        git_show = ["git", "show", f"HEAD:{ruta}"]
        antes = subprocess.run(git_show, capture_output=True, text=True, encoding="utf-8", check=True).stdout
        with open(ruta, encoding="utf-8") as f:
            ahora = f.read()
        resultado = revisar(antes, ahora)
        fallas += resultado != "ok"
        print(f"{resultado}: {ruta}")
    if not archivos:
        print("no hay .py modificados")
    return 1 if fallas else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
