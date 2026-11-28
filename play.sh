#!/data/data/com.termux/files/usr/bin/bash
cd ~/world_player
export PYTHONPATH="$PWD/_shim:$PWD/_tools"
export PYTHONUTF8=1
export PYTHONNOUSERSITE=1
export PV_F_MONO=/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSansMono.ttf
export PV_F_MONO_B=/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSansMono-Bold.ttf
export PV_F_CJK=/system/fonts/NotoSansCJK-Regular.ttc
export PV_F_SYM=/system/fonts/NotoSansSymbols-Regular-Subsetted2.ttf
exec python _tools/tui_live.py "$@"