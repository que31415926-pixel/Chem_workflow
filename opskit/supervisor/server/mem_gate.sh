#!/bin/bash
# mem_gate.sh -- 内存闸门（v2）。每 60 秒一轮。
# MemAvailable < 14 GB 且还没暂停过 -> 暂停（SIGSTOP）最近一分钟 RSS 涨得最多的运行中 step（并列取 RSS 最大者）；
# 暂停 2 分钟后仍 < 8 GB -> 再暂停下一个（永远不暂停最后一个在跑的）。
# MemAvailable >= 35 GB 且距上次动作 >= 10 分钟 -> 恢复（SIGCONT）最早被暂停的那个。
# 注意：SIGSTOP 不释放内存，它只阻止继续增长；真正的内存处置见 prompts/ 里的分级规则。
# 只动本账号、cwd 在 $CF_ROOT/jobs 下的进程。不杀进程，不删文件。被 watchdog.sh 守护。
# v1 的教训：awk 的 NR==FNR 写法在第一个文件为空时会把第二个文件当成第一个，导致永远不暂停；v2 改用 FILENAME。
set -u
R=${CF_ROOT:-$HOME/chemflow_srv}; LOG=$R/mem_gate.log; ST=$R/.mem_gate; mkdir -p "$ST"; touch "$ST/paused" "$ST/tot.prev"
log(){ echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
echo $$ > "$ST/pid"; log "mem_gate v2 start pid $$ paused: $(tr '\n' ' ' < "$ST/paused")"; last=$(date +%s)
while true; do
  mem=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)
  : > "$ST/rss"
  for p in $(pgrep -u "$(id -u)"); do c=$(readlink "/proc/$p/cwd" 2>/dev/null) || continue
    case "$c" in "$R"/jobs/*/*) r=$(awk '/VmRSS/{print $2}' /proc/$p/status 2>/dev/null); echo "$c $p ${r:-0}" >> "$ST/rss";; esac; done
  awk '{t[$1]+=$3} END{for(k in t) print k, t[k]}' "$ST/rss" | sort > "$ST/tot"
  join -a1 "$ST/tot" "$ST/tot.prev" | awk '{print $1, $2, ($3=="" ? 0 : $2-$3)}' > "$ST/grow"; cp "$ST/tot" "$ST/tot.prev"
  awk 'FILENAME==ARGV[1]{s[$1]=1;next} !($1 in s)' "$ST/paused" "$ST/grow" > "$ST/cand"
  running=$(wc -l < "$ST/cand"); now=$(date +%s)
  if { [ "$mem" -lt 14 ] && [ ! -s "$ST/paused" ] && [ "$running" -gt 1 ]; } || { [ "$mem" -lt 8 ] && [ $((now-last)) -ge 120 ] && [ "$running" -gt 1 ]; }; then
    d=$(sort -k3,3nr -k2,2nr "$ST/cand" | head -1 | cut -d' ' -f1)
    if [ -n "$d" ]; then kill -STOP $(awk -v d="$d" '$1==d{print $2}' "$ST/rss"); echo "$d" >> "$ST/paused"; last=$now; log "PAUSE $d (MemAvailable ${mem} GB)"; fi
  elif [ "$mem" -ge 35 ] && [ -s "$ST/paused" ] && [ $((now-last)) -ge 600 ]; then
    d=$(head -1 "$ST/paused"); kill -CONT $(awk -v d="$d" '$1==d{print $2}' "$ST/rss") 2>/dev/null
    tail -n +2 "$ST/paused" > "$ST/paused.new"; mv -f "$ST/paused.new" "$ST/paused"; last=$now; log "RESUME $d (MemAvailable ${mem} GB)"
  fi
  sleep 60
done
