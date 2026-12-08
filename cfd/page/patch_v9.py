#!/usr/bin/env python3
"""差價交易分析網頁 2026/12/08 晚上的修改（D：實驗帳戶「金屬突破」）。
用法：python3 patch_v9.py <舊版 index.html（blob 2391554）> <新版> [exp_core.js] [exp_ui.js]
每一處都用「原文剛好出現一次」來定位。只加東西：分析、評分、門檻、追蹤、原本的模擬戰都沒有動。"""
import os, sys
src, dst = sys.argv[1], sys.argv[2]
here = os.path.dirname(os.path.abspath(__file__))
core = open(sys.argv[3] if len(sys.argv) > 3 else os.path.join(here, 'exp_core.js'), encoding='utf-8').read()
ui_path = sys.argv[4] if len(sys.argv) > 4 else os.path.join(here, 'exp_ui.js')
s = open(src, encoding='utf-8').read(); done = []
def rep(old, new, name):
    global s
    n = s.count(old)
    if n != 1: sys.exit(f"patch '{name}': expected exactly 1 match, found {n}")
    s = s.replace(old, new); done.append(name)

# 核心：放在交易時段（Mkt）那一段後面
MKT_END = "if (typeof module !== 'undefined' && typeof globalThis !== 'undefined') globalThis.Mkt = M;\n})(typeof globalThis !== 'undefined' ? globalThis : this);\n"
rep(MKT_END, MKT_END + "\n" + core, 'exp-core')

if os.path.exists(ui_path):
    exec(open(os.path.join(here, 'patch_v9_ui.py'), encoding='utf-8').read())

open(dst, 'w', encoding='utf-8').write(s)
print('applied:', ', '.join(done))
