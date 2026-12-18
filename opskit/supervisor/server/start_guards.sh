#!/bin/bash
# start_guards.sh -- 在服务器上启动（或确认已在运行）watchdog、两个闸门和资源采样器。可重复执行，不会开第二份。
# 用法：把 server/*.sh 拷到 $CF_ROOT 后，在服务器上运行 bash start_guards.sh
# 先试运行一次：DRY=1 bash watchdog.sh（只跑一轮，HEALTH 打到屏幕，不做任何动作）。
set -u
R=${CF_ROOT:-$HOME/chemflow_srv}; cd "$R" || exit 2; mkdir -p jobs
alive(){ local p; p=$(cat "$R/.$1/pid" 2>/dev/null); [ -n "$p" ] && kill -0 "$p" 2>/dev/null && grep -q "$1.sh" "/proc/$p/cmdline" 2>/dev/null; }
for g in watchdog mem_gate io_pressure_gate res_sampler; do
  if alive "$g"; then echo "$g running pid $(cat "$R/.$g/pid")"
  else (nohup bash "$R/$g.sh" >/dev/null 2>&1 </dev/null &); sleep 2; echo "$g started"; fi
done
sleep 5; cat "$R/HEALTH.json" 2>/dev/null; echo; tail -n 3 "$R/watchdog.log" 2>/dev/null
