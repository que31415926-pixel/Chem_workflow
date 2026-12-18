#!/bin/bash
# run_job.sh -- 依次运行一个作业的编号 step（NN_name/）。用法：bash run_job.sh <job>
# 每个 step 目录里恰好一个 .inp；可选 NEEDS 文件："<相对 step 目录的源文件> <输入里期望的文件名>"。
# 已有 DONE 的 step 跳过。启动前等待（写 WAITING）直到：HOLD_NEW != 1、MemAvailable >= nprocs x maxcore + 4 GB、根盘剩余 >= 80 GB。
# 标志文件：START（开始）-> END（结束）-> DONE 或 FAILED（附原因）；全部完成写 JOB_DONE。
# 程序路径用环境变量指定，固定一个版本，整个课题不换（同一二进制 sha256）。
set -u
MPI_HOME=${MPI_HOME:-/opt/openmpi}
export PATH=$MPI_HOME/bin:$PATH
export LD_LIBRARY_PATH=$MPI_HOME/lib:${LD_LIBRARY_PATH:-}
# several MPI jobs share a node: never pin two jobs onto the same cores
export OMPI_MCA_hwloc_base_binding_policy=none
export OMPI_MCA_rmaps_base_oversubscribe=1
ORCA=${ORCA_BIN:-/opt/orca/orca}
R=${CF_ROOT:-$(cd "$(dirname "$0")" && pwd)}
job=$1; cd "$R/jobs/$job" || exit 2
for step in $(ls -d [0-9][0-9]_*/ | sort); do
  step=${step%/}; cd "$step"
  if [ -f DONE ]; then cd ..; continue; fi
  if [ -f NEEDS ]; then read src dst < NEEDS; [ -f "$src" ] || { echo "missing $src" > FAILED; exit 3; }; cp "$src" "$dst"; fi
  inp=$(ls *.inp | head -1); base=${inp%.inp}
  np=$(grep -oiP '^%pal\s+nprocs\s+\K[0-9]+' "$inp" | head -1); mc=$(grep -oiP '^%maxcore\s+\K[0-9]+' "$inp" | head -1)
  need=$(( ${np:-1} * ${mc:-2000} / 1024 + 4 ))
  while :; do
    h=$(cat "$R/HOLD_NEW" 2>/dev/null || echo 0); mem=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)
    free=$(df -BG --output=avail / | tail -1 | tr -dc 0-9)
    [ "$h" != 1 ] && [ "$mem" -ge "$need" ] && [ "$free" -ge 80 ] && break
    echo "$(date -u +%FT%TZ) waiting: HOLD_NEW=$h mem=${mem}G need=${need}G disk=${free}G" > WAITING; sleep 120
  done
  [ -f WAITING ] && mv -f WAITING WAITED
  date -u +%FT%TZ > START
  "$ORCA" "$inp" > "$base.out" 2> "$base.err"
  date -u +%FT%TZ > END
  if grep -q "ORCA TERMINATED NORMALLY" "$base.out"; then touch DONE; else echo "abnormal termination" > FAILED; exit 4; fi
  cd ..
done
touch JOB_DONE
