#!/bin/bash
# res_sampler.sh -- 资源采样器。用法：nohup bash res_sampler.sh >/dev/null 2>&1 </dev/null &
# 每 30 秒，对 $CF_ROOT/jobs 下每个运行中的 step（有 START、无 END）往 <step>/RES.tsv 追加一行：
# utc  n_procs  sum_rss_mb  sum_pss_mb  max_hwm_mb  modules  du_mb  opt_cycles  mem_avail_gb  load1
# 用途：估算每类作业每核的真实内存（部署前预算用）、看卡在哪个模块。
# 对作业进程只读；只写 RES.tsv 和自己的 pid/log。不杀进程，不删文件。
set -u
R=${CF_ROOT:-$HOME/chemflow_srv}; ST=$R/.res_sampler; mkdir -p "$ST"; echo $$ > "$ST/pid"
echo "$(date -u +%FT%TZ) res_sampler start pid $$" >> "$R/res_sampler.log"
while true; do
  declare -A P=(); 
  for p in $(pgrep -u "$(id -u)"); do c=$(readlink "/proc/$p/cwd" 2>/dev/null) || continue
    case "$c" in "$R"/jobs/*/[0-9][0-9]_*) P[$c]="${P[$c]:-} $p";; esac; done
  ma=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo); l1=$(cut -d' ' -f1 /proc/loadavg)
  for s in "${!P[@]}"; do [ -f "$s/START" ] && [ ! -f "$s/END" ] || continue
    n=0; rss=0; pss=0; hwm=0; mods=""
    for p in ${P[$s]}; do n=$((n+1))
      r=$(awk '/VmRSS/{print $2}' /proc/$p/status 2>/dev/null); h=$(awk '/VmHWM/{print $2}' /proc/$p/status 2>/dev/null)
      q=$(awk '/^Pss:/{print $2}' /proc/$p/smaps_rollup 2>/dev/null); m=$(cat /proc/$p/comm 2>/dev/null)
      rss=$((rss+${r:-0})); pss=$((pss+${q:-0})); [ "${h:-0}" -gt "$hwm" ] && hwm=${h:-0}
      case " $mods " in *" $m "*) ;; *) mods="$mods $m";; esac; done
    du=$(du -sm "$s" 2>/dev/null | cut -f1); cyc=$(grep -c "GEOMETRY OPTIMIZATION CYCLE" "$s"/*.out 2>/dev/null | awk -F: '{s+=$NF} END{print s+0}')
    printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n" "$(date -u +%FT%TZ)" "$n" $((rss/1024)) $((pss/1024)) $((hwm/1024)) "${mods# }" "${du:-0}" "$cyc" "$ma" "$l1" >> "$s/RES.tsv"
  done
  unset P; sleep 30
done
