#!/bin/bash
# io_pressure_gate.sh -- I/O 压力闸门（v3）。每 15 秒一轮，读 /proc/pressure/io 的 full avg10。
# full > 60 -> 暂停最近 15 秒写得最多的未暂停 step；2 分钟后仍 > 60 -> 再暂停下一个（必要时全部）。
# full < 25 -> 恢复最早暂停的那个，每分钟最多一个。
# 跳过被 mem_gate 或 watchdog 暂停的 step，也从不恢复它们。不杀进程，不删文件。被 watchdog.sh 守护。
# v2 的教训：只暂停一个时，暂停会在两个 step 之间来回切换，总有一个把磁盘写满；v3 才是真正的限流。
set -u
R=${CF_ROOT:-$HOME/chemflow_srv}; LOG=$R/io_pressure_gate.log; ST=$R/.io_pressure_gate; mkdir -p "$ST"; : > "$ST/paused"; : > "$ST/sz.prev"
log(){ echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
echo $$ > "$ST/pid"; log "io_pressure_gate v3 start pid $$"; n=0; np=0; tp=0; tr=0
pids_of(){ for p in $(pgrep -u "$(id -u)"); do [ "$(readlink /proc/$p/cwd 2>/dev/null)" = "$1" ] && echo $p; done; }
others(){ cat "$R/.mem_gate/paused" "$R/.watchdog/stopped" 2>/dev/null; }
while true; do
  full=$(awk '/^full/{split($2,a,"="); print int(a[2])}' /proc/pressure/io)
  : > "$ST/sz"
  for s in $(ls -d "$R"/jobs/*/[0-9][0-9]_*/ 2>/dev/null); do s=${s%/}; [ -f "$s/START" ] && [ ! -f "$s/END" ] || continue
    echo "$s $(du -sk "$s" | cut -f1)" >> "$ST/sz"; done
  others > "$ST/skip"; cat "$ST/paused" >> "$ST/skip"
  best=$(awk 'FILENAME==ARGV[1]{k[$1]=1;next} FILENAME==ARGV[2]{o[$1]=$2;next} !($1 in k){g=$2-(($1 in o)?o[$1]:$2); print g, $2, $1}' "$ST/skip" "$ST/sz.prev" "$ST/sz" | sort -k1,1nr -k2,2nr | head -1)
  cp "$ST/sz" "$ST/sz.prev"; now=$(date +%s)
  if [ "$full" -gt 60 ] && [ -n "$best" ] && { [ ! -s "$ST/paused" ] || [ $((now-tp)) -ge 120 ]; }; then
    d=${best#* }; d=${d#* }; p=$(pids_of "$d")
    [ -n "$p" ] && { kill -STOP $p; echo "$d" >> "$ST/paused"; tp=$now; np=$((np+1)); log "PAUSE $d (full $full, paused now $(wc -l < "$ST/paused"))"; }
  elif [ "$full" -lt 25 ] && [ -s "$ST/paused" ] && [ $((now-tr)) -ge 60 ]; then
    d=$(head -1 "$ST/paused"); others | grep -qxF "$d" || kill -CONT $(pids_of "$d") 2>/dev/null
    tail -n +2 "$ST/paused" > "$ST/paused.new"; mv -f "$ST/paused.new" "$ST/paused"; tr=$now; log "RESUME $d (full $full)"
  fi
  n=$((n+1)); [ $((n % 20)) = 0 ] && { log "io full avg10=$full pauses_last_5min=$np paused=$(tr '\n' ' ' < "$ST/paused")"; np=0; }
  sleep 15
done
