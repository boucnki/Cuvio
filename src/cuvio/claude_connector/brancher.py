"""Branche Cuvio à Claude Desktop (INSTALLER_CLAUDE.bat) ou à ChatGPT
(INSTALLER_CHATGPT.bat, argument ``chatgpt``)."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from cuvio.claude_connector import install  # noqa: E402


def main_chatgpt() -> int:
    try:
        config = install.install_into_chatgpt()
    except (OSError, ValueError) as exc:
        print(f"\nJe n'ai rien modifié : {exc}")
        command, script = install.chatgpt_manual()
        print("\nÀ la main : ChatGPT > Paramètres > Serveurs MCP > Ajouter un serveur (STDIO)")
        print(f"  Nom : cuvio\n  Commande : {command}\n  Argument : {script}")
        return 1
    print("\nC'est écrit dans la configuration de ChatGPT (partagée avec Codex) :")
    print(f"  {config}")
    print("\nIl reste à :")
    print("  1. quitter l'application ChatGPT pour ordinateur complètement, puis la rouvrir ;")
    print("  2. vérifier : ChatGPT > Paramètres > Serveurs MCP doit montrer cuvio")
    print("     (ou taper /mcp dans une conversation) ;")
    print("  3. ouvrir Cuvio et cocher Claude > Autoriser Claude à piloter Cuvio")
    print("     (la même case sert pour ChatGPT).")
    print("\nChatGPT demande confirmation avant chaque action qui modifie le montage ;")
    print("les lectures (timeline, image du lecteur…) passent sans question.")
    print("Le site chatgpt.com ne peut pas se brancher : il faut l'application pour ordinateur.")
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1].lower() == "chatgpt":
        return main_chatgpt()
    try:
        written = install.install_into_claude_desktop()
    except (OSError, ValueError) as exc:
        print(f"\nJe n'ai rien modifié : {exc}")
        written = []
    bundle = None
    try:
        bundle = install.build_bundle()
    except OSError:
        pass
    if written:
        print("\nC'est écrit dans la configuration de Claude :")
        for path in written:
            print(f"  {path}")
        print("\nIl reste à :")
        print("  1. quitter Claude complètement (clic droit sur son icône près de l'horloge > Quitter),")
        print("     puis le rouvrir ;")
        print("  2. vérifier : Claude > Paramètres > Extensions, « Serveurs MCP locaux » doit montrer cuvio ;")
        print("  3. ouvrir Cuvio et cocher Claude > Autoriser Claude à piloter Cuvio.")
    if bundle is not None:
        print("\nSi cuvio n'apparaît toujours pas dans Claude, deuxième méthode :")
        print("  glisse ce fichier dans Claude > Paramètres > Extensions (là où il est écrit")
        print("  « Glisser les fichiers .MCPB ou .DXT ici ») :")
        print(f"  {bundle}")
        try:
            install.reveal(bundle)
        except OSError:
            pass
    return 0 if written or bundle is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
