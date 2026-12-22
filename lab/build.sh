#!/bin/sh
# Builds lab/build/lab.apk with the Android SDK tools only (no Gradle).
set -e
cd "$(dirname "$0")"
SDK="${ANDROID_HOME:-$HOME/Library/Android/sdk}"
TOOLS="$SDK/build-tools/$(ls "$SDK/build-tools" | sort -V | tail -1)"
JAR="$SDK/platforms/android-35/android.jar"
rm -rf build && mkdir -p build/classes
"$TOOLS/aapt2" compile --dir res -o build/res.zip
"$TOOLS/aapt2" link -I "$JAR" --manifest AndroidManifest.xml --java build/gen -o build/raw.apk build/res.zip
javac -nowarn --release 17 -cp "$JAR" -d build/classes build/gen/dev/atlas/lab/R.java src/dev/atlas/lab/LabActivity.java
"$TOOLS/d8" --min-api 26 --lib "$JAR" --output build $(find build/classes -name '*.class')
(cd build && zip -q raw.apk classes.dex)
"$TOOLS/zipalign" -f 4 build/raw.apk build/aligned.apk
[ -f debug.keystore ] || keytool -genkeypair -keystore debug.keystore -storepass android -keypass android -alias lab -keyalg RSA -validity 10000 -dname "CN=Atlas Lab" 2>/dev/null
"$TOOLS/apksigner" sign --ks debug.keystore --ks-pass pass:android --out build/lab.apk build/aligned.apk
echo "lab/build/lab.apk"
