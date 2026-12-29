"""Skrot hasla administratora panelu (wartosc zmiennej ADMIN_PASSWORD_HASH).

Uzycie: & .\\server\\.venv\\Scripts\\python.exe server\\tools\\hash_password.py
Haslo wpisywane bez echa (getpass) - nie trafia na ekran, do historii polecen ani do repo.
"""
from getpass import getpass

from werkzeug.security import generate_password_hash

first = getpass("Haslo administratora: ")
if len(first) < 12:
    raise SystemExit("Za krotkie - minimum 12 znakow.")
if getpass("Powtorz haslo: ") != first:
    raise SystemExit("Hasla sie roznia.")
print(generate_password_hash(first))