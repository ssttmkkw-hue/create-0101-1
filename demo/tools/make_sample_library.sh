#!/bin/bash
# 用 macOS 系统语音生成几段"假评书"，只为测试音频库链路。真用时换成真实音频文件。
cd "$(dirname "$0")/.."
TMP=$(mktemp -d)
make() { # 分类 作者 作品 回数
  dir="library/$1/$2/$3"; mkdir -p "$dir"
  for i in $(seq 1 $4); do
    f="$dir/第$(printf %03d $i)回.m4a"; [ -f "$f" ] && continue
    say -v Tingting -r 170 -o "$TMP/s.aiff" "这是测试音频。$2，$3，第${i}回。真正使用时，请把评书音频文件放进音频库文件夹，替换掉这段测试音频。上回书说到，好汉们聚义瓦岗寨，咱们这回接着往下说。"
    afconvert -f m4af -d aac "$TMP/s.aiff" "$f"
  done
}
make 评书 单田芳 隋唐演义 3
make 评书 单田芳 三侠五义 2
make 评书 袁阔成 三国演义 2
make 评书 田连元 杨家将 2
make 历史 讲座 明朝那些事儿 2
rm -rf "$TMP"
echo "测试音频库已生成："; find library -name "*.m4a" | sort
