#!/bin/bash
# stop_step.sh -- 停掉一个正在运行的 step（模板：每次复制一份，只改 HOST、STEPS 和 DR 编号）。
# 何时用：作业已经没有意义（路径错了、被别的结果取代）、或在抢主线资源，且有书面授权；停之前先写偏差记录（DR），汇报第一行说明。
# 做法：只给 cwd 正好是该 step 目录的本账号进程发 SIGTERM；保留 run_job.sh，让它自己写 END/FAILED；
#       写 STOPPED_<DR> 文件说明原因；40 秒后确认进程已退出。
# 不用 SIGKILL，不碰别人的进程，不删任何文件。
set -u
HOST=${CF_HOST:?set CF_HOST}; SRV=${CF_ROOT_REMOTE:-chemflow_srv}; KEY=${CF_SSH_KEY:-$HOME/.ssh/id_ed25519}
STEPS="job_x/01_step_name"            # 每次要改：一个或多个 <job>/<NN_step>
DR="DR-NN"; WHY="short reason, who authorised it"
S="ssh -n -i $KEY -o BatchMode=yes -o ConnectTimeout=90 $HOST"
$S "cd ~/$SRV
ALL=''
for J in $STEPS; do D=\$PWD/jobs/\$J
  [ -f \$D/START ] && [ ! -f \$D/END ] || { echo \"REFUSE: \$J not running\"; exit 1; }
  P=''; for p in \$(pgrep -u \$(id -u)); do [ \"\$(readlink /proc/\$p/cwd 2>/dev/null)\" = \"\$D\" ] || continue
    c=\$(tr '\0' ' ' < /proc/\$p/cmdline); case \"\$c\" in *run_job.sh*) echo \"keep \$p \$c\";; *) P=\"\$P \$p\";; esac; done
  [ -n \"\$P\" ] || { echo \"REFUSE: no compute processes in \$J\"; exit 2; }
  echo \"\$J before:\"; for p in \$P; do echo \"\$p \$(ps -o stat= -p \$p) \$(tr '\0' ' ' < /proc/\$p/cmdline | cut -c1-70)\"; done
  echo \"\$(date -u +%FT%TZ) SIGTERM ($DR: $WHY): \$P\" >> \$D/STOPPED_$DR
  ALL=\"\$ALL \$P\"; done
kill -TERM \$ALL; sleep 40
echo 'after 40 s:'; for p in \$ALL; do [ -d /proc/\$p ] && echo \"\$p still alive\" || echo \"\$p gone\"; done
for J in $STEPS; do ls jobs/\$J/END jobs/\$J/FAILED 2>&1; cat jobs/\$J/FAILED 2>/dev/null; done
cat HEALTH.json"
echo "exit=$?"
