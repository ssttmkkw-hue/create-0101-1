#!/bin/bash
# 取本地唤醒要用的程序库和模型（sherpa-onnx，Apache-2.0），编译 APK 之前跑一次。太大，不进 git。
# 用法：android/fetch_wake.sh [已经下载好的文件夹]
set -euo pipefail
cd "$(dirname "$0")/app"
D="${1:-$(mktemp -d)}"
U=https://github.com/k2-fsa/sherpa-onnx/releases/download
AAR=sherpa-onnx-static-link-onnxruntime-1.13.8.aar
KWS=sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20
[ -f "$D/$AAR" ] || curl -fL -o "$D/$AAR" "$U/v1.13.8/$AAR"
[ -f "$D/$KWS.tar.bz2" ] || curl -fL -o "$D/$KWS.tar.bz2" "$U/kws-models/$KWS.tar.bz2"
shasum -a 256 -c - <<S
b22c3fc1b6a45666d28892bb2f7694beeb77a8362d7ebd77c1a5431ec9435471  $D/$AAR
68447f4fbc67e70eee3a93961f36e81e98f47aef73ce7e7ca00885c6cd3616a6  $D/$KWS.tar.bz2
S
T=$(mktemp -d)
mkdir -p libs src/main/jniLibs src/main/assets/wake
unzip -qo "$D/$AAR" classes.jar 'jni/arm64-v8a/*' 'jni/armeabi-v7a/*' -d "$T"
cp "$T/classes.jar" libs/sherpa-onnx.jar
cp -R "$T/jni/arm64-v8a" "$T/jni/armeabi-v7a" src/main/jniLibs/
tar -xjf "$D/$KWS.tar.bz2" -C "$T"
for p in encoder:.int8 decoder: joiner:.int8; do
  n=${p%%:*}; cp "$T/$KWS/$n-epoch-13-avg-2-chunk-8-left-64${p#*:}.onnx" "src/main/assets/wake/$n.onnx"
done
cp "$T/$KWS/tokens.txt" src/main/assets/wake/
echo "zh uāng g ǒu r uì w éi zh uāng g ǒu @-" > src/main/assets/wake/keywords.txt
echo 好了
