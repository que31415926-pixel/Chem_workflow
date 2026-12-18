#!/bin/bash
# lane_scheduler.sh -- 按 rank 门控、带优先级让位的 lane 调度器。
# 用法：nohup bash lane_scheduler.sh <lane> >/dev/null 2>&1 </dev/null &
# 读 $CF_ROOT/<lane>.list（每行 "<job> [priority]"，按顺序），用 run_job.sh 在后台启动作业。
# 启动条件：HOLD_NEW != 1 且 已占用 rank + 新作业 rank <= CORES；有更高优先级的作业在等时让位。
# 同一台机器上所有 lane 共用一把 flock，把"读 HOLD_NEW/rank -> 决定 -> 标记已启动"做成原子操作
# （教训：两条 lane 同时读到空闲 rank，一起启动，结果超过核数上限）。
# 不杀进程，不删文件；跳过已完成、已启动或被别的 lane 认领的作业。
set -u
R=${CF_ROOT:-$HOME/chemflow_srv}; lane=$1; L=$R/$lane.log; CORES=${CORES:-24}
POLL=${PL2_POLL:-120}; LAUNCH_SLEEP=${PL2_LAUNCH_SLEEP:-90}
log(){ echo "$(date -u +%FT%TZ) $*" >> "$L"; }
np_of(){ local i; i=$(ls "$1"/*.inp 2>/dev/null | head -1); local n; n=$(awk 'tolower($0) ~ /^%pal[[:space:]]+nprocs[[:space:]]+[0-9]+/ { n=$3; sub(/[^0-9].*/, "", n); print n; exit }' "$i" 2>/dev/null); echo "${n:-1}"; }
ranks_now(){ local t=0 s
  for s in "$R"/jobs/*/[0-9][0-9]_*/; do s=${s%/}; [ -f "$s/END" ] && continue
    if [ -f "$s/START" ] || [ -f "$s/WAITING" ] || [ -f "$s/.pilot_launched" ]; then t=$(( t + $(np_of "$s") )); fi; done; echo $t; }
integer_or_50(){
  local v=$1 sign= digits
  [[ $v =~ ^[+-]?[0-9]+$ ]] || { echo 50; return; }
  [[ $v == -* ]] && sign=-
  digits=${v#[+-]}
  # Force decimal interpretation, including values with leading zeros.
  if [ "$sign" = - ]; then echo "$(( -10#$digits ))"; else echo "$(( 10#$digits ))"; fi
}
priority_of(){
  local v
  [ -r "$1/PRIO" ] || { echo 50; return; }
  v=$(cat "$1/PRIO" 2>/dev/null) || { echo 50; return; }
  integer_or_50 "$v"
}
mtime_of(){ stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null; }
yield_target(){
  local own=$1 own_prio=$2 other w last mtime now prio best= best_prio=
  now=$(date +%s)
  for other in "$R"/jobs/*; do
    [ -d "$other" ] || continue
    w=${other##*/}; [ "$w" = "$own" ] && continue
    [ -f "$other/PILOT_WAIT" ] && [ -r "$other/PILOT_WAIT" ] || continue
    last=$(tail -n 1 "$other/PILOT_WAIT" 2>/dev/null) || continue
    [[ $last == *waiting* ]] || continue
    mtime=$(mtime_of "$other/PILOT_WAIT") || continue
    [[ $mtime =~ ^[0-9]+$ ]] || continue
    [ $(( now - mtime )) -lt 600 ] || continue
    [ -f "$other/JOB_DONE" ] && continue
    ls "$other"/[0-9][0-9]_*/START >/dev/null 2>&1 && continue
    prio=$(priority_of "$other")
    [ "$prio" -gt "$own_prio" ] || continue
    if [ -z "$best" ] || [ "$prio" -gt "$best_prio" ]; then best=$w; best_prio=$prio; fi
  done
  [ -n "$best" ] && echo "$best $best_prio"
}
names=(); priorities=()
while IFS= read -r line || [ -n "$line" ]; do
  read -r job prio rest <<< "$line"
  [ -z "${job:-}" ] && continue
  [[ $job == \#* ]] && continue
  names+=("$job"); priorities+=("$(integer_or_50 "${prio:-50}")")
done < "$R/$lane.list"
exec 9>>"$R/.lane_start.lock"   # lock shared by all lanes on this host
log "lane $lane start ($(echo ${names[*]}))"
for i in "${!names[@]}"; do
  job=${names[$i]}; pj=${priorities[$i]}; d=$R/jobs/$job
  [ -d "$d" ] || { log "skip $job (no dir)"; continue; }
  [ -f "$d/JOB_DONE" ] && { log "skip $job (done)"; continue; }
  ls "$d"/[0-9][0-9]_*/START >/dev/null 2>&1 && { log "skip $job (started before)"; continue; }
  mkdir "$d/.claim" 2>/dev/null || { log "skip $job (claimed)"; continue; }
  [ -e "$d/PRIO" ] || ( set -C; printf '%s\n' "$pj" > "$d/PRIO" ) 2>/dev/null || :
  first=$(ls -d "$d"/[0-9][0-9]_*/ | sort | head -1); first=${first%/}; need=$(np_of "$first")
  last_yield=
  while :; do
    flock 9   # one lane at a time between reading ranks and marking the step launched
    h=$(cat "$R/HOLD_NEW" 2>/dev/null || echo 0); r=$(ranks_now)
    if [ "$h" != 1 ] && [ $(( r + need )) -le "$CORES" ]; then
      target=$(yield_target "$job" "$pj")
      if [ -z "$target" ]; then break; fi
      read -r w pw <<< "$target"
      echo "$(date -u +%FT%TZ) waiting: yield to $w (prio $pw > $pj) ranks=$r need=$need cores=$CORES" > "$d/PILOT_WAIT"
      if [ "$last_yield" != "$target" ]; then log "yield $job to $w (prio $pw > $pj)"; last_yield=$target; fi
    else
      echo "$(date -u +%FT%TZ) waiting: HOLD_NEW=$h ranks=$r need=$need cores=$CORES" > "$d/PILOT_WAIT"
      last_yield=
    fi
    flock -u 9
    sleep "$POLL"
  done
  [ -f "$d/PILOT_WAIT" ] && echo "$(date -u +%FT%TZ) started" >> "$d/PILOT_WAIT"
  touch "$first/.pilot_launched"; flock -u 9; log "start $job (ranks before $r, need $need)"
  ( bash "$R/run_job.sh" "$job" < /dev/null; echo "$(date -u +%FT%TZ) end $job rc=$?" >> "$L" ) >/dev/null 2>&1 &
  sleep "$LAUNCH_SLEEP"
done
wait
log "lane $lane finished"
