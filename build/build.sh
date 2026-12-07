#!/bin/bash
# Собирает установщик Windows на Linux: Python из NuGet + колёса win_amd64 + NSIS.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HERE/../app"
VERSION=$(python3 -c "import re;print(re.search(r'VERSION = \"(.+?)\"', open('$APP/version.py').read()).group(1))")
PYVER=3.12.10
W=/tmp/nasbuild
rm -rf "$W/stage" && mkdir -p "$W/dl" "$W/stage"
[ -f "$W/dl/python.nupkg" ] || curl -sSL -o "$W/dl/python.nupkg" "https://api.nuget.org/v3-flatcontainer/python/$PYVER/python.$PYVER.nupkg"
rm -rf "$W/py" && mkdir -p "$W/py" && (cd "$W/py" && python3 -m zipfile -e "$W/dl/python.nupkg" .)
RT="$W/stage/runtime"
mv "$W/py/tools" "$RT"
rm -rf "$RT/include" "$RT/libs" "$RT/Lib/test" "$RT/Lib/idlelib" "$RT/Lib/tkinter" "$RT/Lib/turtledemo" \
       "$RT/Lib/ensurepip" "$RT/Lib/lib2to3" "$RT/Lib/unittest/test" "$RT/DLLs/_tkinter.pyd" "$RT/DLLs/tcl86t.dll" "$RT/DLLs/tk86t.dll"
find "$RT" -name "__pycache__" -type d -prune -exec rm -rf {} +
# зависимости
rm -rf "$W/wheels" && pip download -q --only-binary=:all: --platform win_amd64 --python-version 3.12 \
    PySide6-Essentials==6.12.1 Pillow -d "$W/wheels"
SP="$RT/Lib/site-packages"; mkdir -p "$SP"
for whl in "$W"/wheels/*.whl; do python3 -m zipfile -e "$whl" "$SP"; done
# убираем ненужные части Qt (QML/Quick, инструменты, переводы кроме русского)
Q="$SP/PySide6"
rm -rf "$Q/qml" "$Q/include" "$Q/typesystems" "$Q/glue" "$Q/scripts" "$Q/examples"
rm -f "$Q"/*.exe
rm -f "$Q"/Qt6Quick*.dll "$Q"/Qt6Qml*.dll "$Q"/Qt6Pdf*.dll "$Q"/Qt6Designer*.dll "$Q"/Qt6Help*.dll \
      "$Q"/Qt6Test.dll "$Q"/Qt6Sql.dll "$Q"/Qt6Concurrent.dll "$Q"/Qt6UiTools.dll "$Q"/Qt6OpenGLWidgets.dll \
      "$Q"/Qt6ShaderTools.dll "$Q"/Qt6Xml.dll "$Q"/Qt6Multimedia*.dll "$Q"/Qt6DBus.dll "$Q"/Qt6Labs*.dll
rm -f "$Q"/QtQuick*.pyd "$Q"/QtQml*.pyd "$Q"/QtPdf*.pyd "$Q"/QtDesigner*.pyd "$Q"/QtHelp*.pyd "$Q"/QtTest*.pyd \
      "$Q"/QtSql*.pyd "$Q"/QtConcurrent*.pyd "$Q"/QtUiTools*.pyd "$Q"/QtOpenGLWidgets*.pyd "$Q"/QtXml*.pyd \
      "$Q"/QtDBus*.pyd "$Q"/QtMultimedia*.pyd
rm -rf "$Q/plugins/sqldrivers" "$Q/plugins/qmltooling" "$Q/plugins/designer" "$Q/plugins/platforminputcontexts" "$Q/plugins/vectorimageformats" "$Q/plugins/imageformats/qpdf.dll"
find "$Q/translations" -type f ! -name "qtbase_ru.qm" -delete 2>/dev/null || true
find "$SP" -name "*.pyi" -delete
# приложение
mkdir -p "$W/stage/app"
cp "$APP"/*.py "$W/stage/app/"
python3 "$HERE/make_icon.py" "$W/stage/app/icon.ico"
cp "$W/stage/app/icon.ico" "$APP/icon.ico"
# python312._pth не нужен: полный Python из NuGet сам видит Lib\site-packages
OUT="$HERE/../dist/NAS-Cleaner-Setup-$VERSION.exe"
mkdir -p "$(dirname "$OUT")"
makensis -V2 -DVERSION="$VERSION" -DSRC="$W/stage" -DOUTFILE="$OUT" "$HERE/installer.nsi"
ls -la "$OUT"
