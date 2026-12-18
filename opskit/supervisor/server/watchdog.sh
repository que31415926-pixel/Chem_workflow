#!/bin/bash
# watchdog.sh -- 服务器守护（v3）。每 60 秒一轮，服务器健康优先于计算进度。
# 只动本账号、且 cwd 在 $CF_ROOT/jobs/<job>/<step> 下的进程；从不杀进程，从不删文件。
#  - 磁盘剩余 < 50 GB：SIGSTOP 暂停最近一分钟涨得最快的 step；< 25 GB：暂停所有还在涨的 step；
#    > 100 GB：每次恢复（SIGCONT）一个，间隔至少 10 分钟。
#  - HOLD_NEW=1（run_job / lane 调度器不再启动新 step），任一条件成立即触发：
#      MemAvailable < 25 GB | 磁盘 < 80 GB | swap 占用 > 75 % | load5 > 1.25 x 物理核数 |
#      按 30 分钟增长率 3 小时内降到 80 GB | 我方运行的 MPI rank 数 > 物理核数
#    HOLD_NEW=0 需要连续 3 次同时满足：mem >= 35、disk >= 100、swap < 50 %、load5 < 核数、6 小时内不会降到 80 GB、rank <= 核数（滞回）。
#  - 每轮原子写 HEALTH.json；每 5 分钟往 watchdog.log 写一行 HEALTH（级别 OK/WARN/CRIT）。
#  - mem_gate.sh 或 io_pressure_gate.sh 没在运行时自动重启（自愈），并记日志。
#  - watchdog 是 HOLD_NEW 的唯一写入者。
# 阈值是运维参数，不是科学判据，写在下面的代码里；要改就直接改数字，并在偏差记录（DR）里写明。
# 试运行：DRY=1 bash watchdog.sh  -> 只跑一轮，不暂停/恢复、不写 HOLD_NEW、不自愈，HEALTH 打到 stdout。
set -u
DRY=${DRY:-0}
R=${CF_ROOT:-$HOME/chemflow_srv}; LOG=$R/watchdog.log; ST=$R/.watchdog
if [ "$DRY" = 1 ]; then ST=$(mktemp -d); LOG=/dev/stdout; cp "$R/.watchdog/stopped" "$R/.watchdog/sizes" "$ST/" 2>/dev/null; fi
mkdir -p "$ST"; touch "$ST/stopped" "$ST/sizes"
log(){ echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
[ "$DRY" = 1 ] || echo $$ > "$ST/pid"; log "watchdog v3 start pid $$ dry=$DRY"
CORES=$(lscpu -p=CORE,SOCKET 2>/dev/null | grep -v '^#' | sort -u | wc -l); [ "${CORES:-0}" -gt 0 ] || CORES=24
last_resume=0; n=0; clear_ok=0; : > "$ST/disk_hist"
alive(){ local f=$1; local p; p=$(cat "$R/.$f/pid" 2>/dev/null); [ -n "$p" ] && kill -0 "$p" 2>/dev/null && grep -q "$f.sh" "/proc/$p/cmdline" 2>/dev/null; }
while true; do
  now=$(date +%s)
  free=$(df -BG --output=avail / | tail -1 | tr -dc 0-9)
  mem=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)
  swt=$(awk '/SwapTotal/{print $2}' /proc/meminfo); swf=$(awk '/SwapFree/{print $2}' /proc/meminfo)
  swp=0; [ "${swt:-0}" -gt 0 ] && swp=$(( (swt - swf) * 100 / swt ))
  load5=$(awk '{print $2}' /proc/loadavg); load5i=${load5%.*}
  : > "$ST/procs.new"
  for p in $(pgrep -u "$(id -u)"); do c=$(readlink "/proc/$p/cwd" 2>/dev/null) || continue
    case "$c" in "$R"/jobs/*/*) echo "$c $p" >> "$ST/procs.new";; esac; done
  mv -f "$ST/procs.new" "$ST/procs"
  : > "$ST/sizes.new"
  for d in $(cut -d' ' -f1 "$ST/procs" | sort -u); do
    s=$(du -sk "$d" 2>/dev/null | cut -f1); o=$(awk -v d="$d" '$1==d{print $2}' "$ST/sizes"); echo "$d $s $(( s - ${o:-$s} ))" >> "$ST/sizes.new"; done
  mv -f "$ST/sizes.new" "$ST/sizes"
  pause(){ grep -qxF "$1" "$ST/stopped" && return; [ "$DRY" = 1 ] && { log "DRY would PAUSE $1"; return; }; kill -STOP $(awk -v d="$1" '$1==d{print $2}' "$ST/procs") 2>/dev/null; echo "$1" >> "$ST/stopped"; log "PAUSE $1 (disk free ${free} GB)"; }
  if [ "$free" -lt 25 ]; then
    for d in $(awk '$3>0{print $1}' "$ST/sizes"); do pause "$d"; done
  elif [ "$free" -lt 50 ]; then
    d=$(awk 'FILENAME==ARGV[1]{s[$1]=1;next} !($1 in s) && $3>0' "$ST/stopped" "$ST/sizes" | sort -k3,3nr | awk '{print $1; exit}'); [ -n "$d" ] && pause "$d"
  elif [ "$DRY" != 1 ] && [ "$free" -gt 100 ] && [ -s "$ST/stopped" ] && [ $(( now - last_resume )) -ge 600 ]; then
    d=$(head -1 "$ST/stopped"); kill -CONT $(awk -v d="$d" '$1==d{print $2}' "$ST/procs") 2>/dev/null
    tail -n +2 "$ST/stopped" > "$ST/stopped.new"; mv -f "$ST/stopped.new" "$ST/stopped"; last_resume=$now; log "RESUME $d (disk free ${free} GB)"
  fi
  # disk growth over the last 30 min (GB/h, positive = filling) and hours until 80 GB free
  echo "$now $free" >> "$ST/disk_hist"; tail -n 31 "$ST/disk_hist" > "$ST/disk_hist.new"; mv -f "$ST/disk_hist.new" "$ST/disk_hist"
  read t0 f0 < "$ST/disk_hist"; rate=0; eta=9999
  if [ $(( now - t0 )) -ge 600 ] && [ "$f0" -gt "$free" ]; then rate=$(( (f0 - free) * 3600 / (now - t0) )); [ "$rate" -gt 0 ] && eta=$(( (free - 80) / rate )); [ "$free" -le 80 ] && eta=0; fi
  # our running steps: ranks = sum of %pal nprocs; stale = START without END and without any live process
  ranks=0; stale=""; running=0
  for s in "$R"/jobs/*/[0-9][0-9]_*/; do s=${s%/}; [ -f "$s/START" ] && [ ! -f "$s/END" ] || continue
    if grep -q "^$s " "$ST/procs"; then running=$((running+1)); i=$(ls "$s"/*.inp 2>/dev/null | head -1)
      np=$(grep -oiP '^%pal\s+nprocs\s+\K[0-9]+' "$i" 2>/dev/null | head -1); ranks=$(( ranks + ${np:-1} ))
    else stale="$stale ${s#$R/jobs/}"; fi; done
  # guard self-heal
  heal=""
  for g in mem_gate io_pressure_gate; do
    if [ -f "$R/$g.sh" ] && ! alive "$g"; then
      if [ "$DRY" = 1 ]; then log "DRY would SELFHEAL $g"; continue; fi
      # a restarted gate forgets its paused list (io_pressure_gate truncates it): resume those steps first, so nothing stays stopped forever
      for d in $(cat "$R/.$g/paused" 2>/dev/null); do grep -qxF "$d" "$ST/stopped" && continue; kill -CONT $(awk -v d="$d" '$1==d{print $2}' "$ST/procs") 2>/dev/null; log "SELFHEAL resumed $d (paused by dead $g)"; done
      (cd "$R" && nohup bash "$R/$g.sh" >/dev/null 2>&1 </dev/null &); heal="$heal $g"; log "SELFHEAL restarted $g.sh (was not running)"; fi; done
  # HOLD_NEW decision (watchdog is the only writer of HOLD_NEW)
  why=""
  [ "$mem" -lt 25 ] && why="$why mem<25"; [ "$free" -lt 80 ] && why="$why disk<80"; [ "$swp" -gt 75 ] && why="$why swap>75%"
  [ "$load5i" -gt $(( CORES * 5 / 4 )) ] && why="$why load5>1.25xcores"; [ "$eta" -lt 3 ] && why="$why diskETA<3h"; [ "$ranks" -gt "$CORES" ] && why="$why ranks>cores"
  h=$(cat "$R/HOLD_NEW" 2>/dev/null || echo 0); HN=$R/HOLD_NEW; [ "$DRY" = 1 ] && HN=$ST/HOLD_NEW
  if [ -n "$why" ]; then clear_ok=0; [ "$h" = 1 ] || { echo 1 > "$HN"; log "HOLD_NEW=1 ($why; mem ${mem} GB, disk ${free} GB, swap ${swp}%, load5 ${load5}, ranks ${ranks}/${CORES}, diskETA ${eta} h)"; }
  else
    if [ "$mem" -ge 35 ] && [ "$free" -ge 100 ] && [ "$swp" -lt 50 ] && [ "$load5i" -lt "$CORES" ] && [ "$eta" -ge 6 ] && [ "$ranks" -le "$CORES" ]; then clear_ok=$((clear_ok+1)); else clear_ok=0; fi
    [ "$h" = 1 ] && [ "$clear_ok" -ge 3 ] && { echo 0 > "$HN"; log "HOLD_NEW=0 (all clear 3 checks; mem ${mem} GB, disk ${free} GB, swap ${swp}%, load5 ${load5})"; }
  fi
  h=$(cat "$R/HOLD_NEW" 2>/dev/null || echo 0)
  # level
  lvl=OK; [ -n "$why" ] && lvl=WARN; [ -n "$stale" ] && lvl=WARN
  { [ "$free" -lt 50 ] || [ "$mem" -lt 12 ] || [ "$swp" -gt 90 ] || [ "$eta" -lt 1 ]; } && lvl=CRIT
  for g in mem_gate io_pressure_gate; do [ -f "$R/$g.sh" ] && ! alive "$g" && lvl=CRIT; done
  oom=$(dmesg 2>/dev/null | grep -ciE "out of memory|killed process" || true)
  printf '{"t":"%s","host":"%s","level":"%s","why":"%s","disk_free_gb":%s,"disk_rate_gb_h":%s,"disk_eta_h_to_80":%s,"mem_avail_gb":%s,"swap_used_pct":%s,"load5":%s,"cores":%s,"our_ranks":%s,"running_steps":%s,"paused_disk":%s,"hold_new":%s,"stale_steps":"%s","selfheal":"%s","oom_dmesg":"%s","watchdog_pid":%s}\n' \
    "$(date -u +%FT%TZ)" "$(hostname)" "$lvl" "${why# }" "$free" "$rate" "$eta" "$mem" "$swp" "$load5" "$CORES" "$ranks" "$running" "$(wc -l < "$ST/stopped")" "$h" "${stale# }" "${heal# }" "${oom:-na}" "$$" > "$ST/HEALTH.json.new"
  if [ "$DRY" = 1 ]; then cat "$ST/HEALTH.json.new"; else mv -f "$ST/HEALTH.json.new" "$R/HEALTH.json"; fi
  n=$((n+1)); { [ $((n % 5)) = 1 ] || [ "$lvl" = CRIT ]; } && log "HEALTH $lvl disk ${free} GB (rate ${rate} GB/h, ETA80 ${eta} h) mem ${mem} GB swap ${swp}% load5 ${load5} ranks ${ranks}/${CORES} steps ${running} paused $(wc -l < "$ST/stopped") hold ${h}${why:+ why:$why}${stale:+ stale:$stale}"
  [ "$DRY" = 1 ] && { rm -rf "$ST"; exit 0; }
  sleep 60
done
