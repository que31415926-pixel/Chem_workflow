#!/bin/bash
# health_report.sh -- 一次性只读健康报告（给人或执行 agent 看）。以 ALERT 开头的行需要处理。
# 用法：bash health_report.sh
R=${CF_ROOT:-$HOME/chemflow_srv}
echo "== $(hostname) $(date -u +%FT%TZ) cores $(nproc)"
read l1 l5 l15 _ < /proc/loadavg; echo "load $l1 $l5 $l15"
free -g | head -3
df -h / | tail -1; df -i / | tail -1
fr=$(df -BG --output=avail / | tail -1 | tr -dc 0-9); mem=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)
swp=$(awk '/SwapTotal/{t=$2}/SwapFree/{f=$2}END{print int((t-f)/1048576)}' /proc/meminfo)
iu=$(df --output=ipcent / | tail -1 | tr -dc 0-9); dst=$(ps -eo stat= | grep -c '^D')
iow=$(awk '/^cpu /{print $6}' /proc/stat); sleep 2; iow2=$(awk '/^cpu /{print $6}' /proc/stat)
echo "disk_free ${fr}G mem_avail ${mem}G swap_used ${swp}G inode ${iu}% Dstate $dst iowait_ticks/2s $((iow2-iow))"
[ "$fr" -lt 80 ] && echo "ALERT disk free ${fr} GB < 80"
[ "$mem" -lt 15 ] && echo "ALERT MemAvailable ${mem} GB < 15"
[ "$swp" -gt 4 ] && echo "ALERT swap used ${swp} GB"
[ "${iu:-0}" -gt 90 ] && echo "ALERT inode use ${iu}%"
[ "$dst" -gt 8 ] && echo "ALERT $dst processes in D state (I/O stuck?)"
awk -v c=$(nproc) -v l=$l5 'BEGIN{if (l > c) print "ALERT load5 " l " > threads " c}'
if [ -d $R ]; then
  wp=$(cat $R/.watchdog/pid 2>/dev/null); [ -n "$wp" ] && kill -0 $wp 2>/dev/null && echo "watchdog alive pid $wp" || echo "ALERT watchdog not running"
  echo "HOLD_NEW=$(cat $R/HOLD_NEW 2>/dev/null || echo 0)"; tail -n 4 $R/watchdog.log 2>/dev/null
  echo "-- steps"; for f in $(ls -d $R/jobs/*/[0-9]*_*/ 2>/dev/null); do j=${f#$R/jobs/}
    [ -f $f/START ] && [ ! -f $f/DONE ] && [ ! -f $f/FAILED ] && echo "RUNNING $j since $(cat $f/START) $(du -sh $f 2>/dev/null | cut -f1)"
    [ -f $f/WAITING ] && echo "WAITING $j $(cat $f/WAITING)"; [ -f $f/FAILED ] && echo "ALERT FAILED $j $(cat $f/FAILED)"; done
  echo "-- lanes"; for l in $R/lane*.log; do echo "$(basename $l): $(tail -n 1 $l)"; done
  echo "-- paused: $(cat $R/.watchdog/stopped 2>/dev/null | tr '\n' ' ')"
  [ -f $R/.io_gate/pid ] && { ip=$(cat $R/.io_gate/pid); kill -0 $ip 2>/dev/null && echo "io_gate alive pid $ip; paused: $(cat $R/.io_gate/paused | tr '\n' ' ')" || echo "ALERT io_gate not running"; tail -n 2 $R/io_gate.log; }
  [ -r /proc/pressure/io ] && echo "io_pressure $(head -1 /proc/pressure/io) | full $(tail -1 /proc/pressure/io)"
fi
echo "-- top memory users (all accounts)"; ps -eo user:12,pid,rss,pcpu,etime,comm --sort=-rss | head -8 | awk 'NR==1{print;next}{$3=int($3/1048576)"G"; print}'
grep -h -i "out of memory\|oom-kill" /var/log/kern.log 2>/dev/null | tail -2
