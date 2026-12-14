from pathlib import Path
from secrets import token_hex

path = Path(__file__).with_name(".env")
if not path.exists() or "DI_LOCAL_PASSWORD=" not in path.read_text():
    with path.open("a") as f:
        f.write("\nDI_LOCAL_PASSWORD=" + token_hex(32) + "\n")
