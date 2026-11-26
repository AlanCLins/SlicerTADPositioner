"""Update the TAD Positioner translation files.

Extracts every _("...") string from TADPositioner.py, keeps the translations that already
exist in Resources/Translations/TADPositioner_<language>.ts, marks new strings as unfinished
and compiles the .qm files with Qt's lrelease (the one shipped with 3D Slicer works).

Usage:
    python3 Utilities/update_translations.py [path/to/lrelease]
"""

import ast
import glob
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, "TADPositioner", "TADPositioner.py")
FOLDER = os.path.join(ROOT, "TADPositioner", "Resources", "Translations")
CONTEXT = "TADPositioner"
LRELEASE_CANDIDATES = [
    "/Applications/Slicer.app/Contents/bin/lrelease",
    "lrelease",
]


def extractMessages(path):
    tree = ast.parse(open(path, encoding="utf-8").read(), path)
    messages = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            messages.append((node.lineno, node.args[0].value))
    seen, unique = set(), []
    for line, text in sorted(messages):
        if text not in seen:
            seen.add(text)
            unique.append((line, text))
    return unique


def readTranslations(path):
    if not os.path.isfile(path):
        return {}
    translations = {}
    for message in ET.parse(path).getroot().iter("message"):
        source = message.findtext("source")
        translation = message.find("translation")
        if source is not None and translation is not None and translation.text and translation.get("type") != "obsolete":
            translations[source] = translation.text
    return translations


def writeTs(path, language, messages, translations):
    root = ET.Element("TS", version="2.1", language=language)
    context = ET.SubElement(root, "context")
    ET.SubElement(context, "name").text = CONTEXT
    missing = 0
    for line, text in messages:
        message = ET.SubElement(context, "message")
        ET.SubElement(message, "location", filename="../../TADPositioner.py", line=str(line))
        ET.SubElement(message, "source").text = text
        translation = ET.SubElement(message, "translation")
        if text in translations:
            translation.text = translations[text]
        else:
            translation.set("type", "unfinished")
            missing += 1
    ET.indent(root)
    with open(path, "wb") as file:
        file.write(b'<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE TS>\n')
        ET.ElementTree(root).write(file, encoding="utf-8")
    return missing


def main():
    lrelease = sys.argv[1] if len(sys.argv) > 1 else next(
        (c for c in LRELEASE_CANDIDATES if os.path.isfile(c) or c == "lrelease"), "lrelease"
    )
    messages = extractMessages(SOURCE)
    os.makedirs(FOLDER, exist_ok=True)
    for tsPath in sorted(glob.glob(os.path.join(FOLDER, "TADPositioner_*.ts"))):
        language = os.path.basename(tsPath)[len("TADPositioner_"):-len(".ts")]
        missing = writeTs(tsPath, language, messages, readTranslations(tsPath))
        subprocess.run([lrelease, "-silent", tsPath, "-qm", tsPath[:-3] + ".qm"], check=True)
        print(f"{language}: {len(messages)} strings, {missing} untranslated")


if __name__ == "__main__":
    main()
