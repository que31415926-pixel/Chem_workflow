#!/bin/bash
# mirror_loop.sh -- 在本地电脑上运行的镜像加推送循环（每 INTERVAL 秒一轮）。
# 每轮对 CF_NODES 里的每台服务器：列出 step 状态 -> 把新 DONE 的 step 用 ssh+tar 拷到本地镜像 ->
# 运行中的 step 只拷 START、.inp 和输出尾部（便于远程查看）-> 把新完成的 step 复制进私有结果仓库并推送。
# 对服务器只读（ssh + tar），从不删服务器上的任何东西。
# 推送前做泄漏检查：发现 .gbw、临时文件、> 50 MB 的文件、私钥块、云账户/预算文件就整轮不提交。
# 结果只进 **私有** 仓库（CF_RESULTS_REPO），绝不进公开的 ChemFlow 仓库。
# 必须从用户自己的终端启动（推送用的是用户自己的 git 凭据；执行 agent 不持有凭据）：
#   nohup caffeinate -i bash mirror_loop.sh >/dev/null 2>&1 </dev/null &      # macOS；Linux 去掉 caffeinate -i
# 选项：--once（只跑一轮）、--nopush（只镜像不推送）。停止：pkill -f mirror_loop.sh
# 已知坑：
#  - ssh 在 while-read 循环里会吞掉 stdin，导致只处理第一个 step；必须用 ssh -n。
#  - 某次 ssh/tail 卡住会让整个循环停几个小时；镜像长时间没更新先看日志。
#  - 用锁目录防止同时开两个循环（两个循环同时跑 git 会互相打架）。
set -u
INTERVAL=${CF_MIRROR_INTERVAL:-300}
ONCE=0; NOPUSH=0
for a in "$@"; do case $a in --once) ONCE=1;; --nopush) NOPUSH=1;; esac; done
: "${CF_MIRROR_DIR:?set CF_MIRROR_DIR}" "${CF_RESULTS_REPO:?set CF_RESULTS_REPO}"
P=$CF_MIRROR_DIR; REPO=$CF_RESULTS_REPO; RSUB=${CF_RESULTS_SUBDIR:-server_results}; RB=$REPO/$RSUB
SRV=${CF_ROOT_REMOTE:-chemflow_srv}   # 服务器上相对家目录的作业根目录
mkdir -p "$P"; LOG=$P/mirror_loop.log; LOCK=$P/.mirror_loop.lock
SSHB="ssh -n -i ${CF_SSH_KEY:-$HOME/.ssh/id_ed25519} -o BatchMode=yes -o ConnectTimeout=25"   # -n：见文件头的已知坑
# CF_NODES="name1=user@host1 name2=user@host2"；CF_GLOB_<name> 可选，默认全部作业
host_of(){ local kv; for kv in ${CF_NODES:?set CF_NODES}; do [ "${kv%%=*}" = "$1" ] && echo "${kv#*=}"; done; }
nodes(){ local kv; for kv in $CF_NODES; do echo "${kv%%=*}"; done; }
glob_of(){ local v=CF_GLOB_$1; echo "${!v:-*/[0-9][0-9]_*/}"; }
log(){ echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
if ! mkdir "$LOCK" 2>/dev/null; then
  old=$(cat "$LOCK/pid" 2>/dev/null); if [ -n "$old" ] && kill -0 "$old" 2>/dev/null; then echo "another mirror loop is running (pid $old)"; exit 1; fi
  rm -f "$LOCK/pid"; rmdir "$LOCK" 2>/dev/null; mkdir "$LOCK" || exit 1
fi
echo $$ > "$LOCK/pid"
trap 'rm -f "$LOCK/pid"; rmdir "$LOCK"' EXIT
EXCL=(--exclude='*.tmp' --exclude='*.tmp.*' --exclude='*tmp*' --exclude='*.densities*' --exclude='*.bas*' --exclude='*.mdciinp*' --exclude='*.hostnames')
RX="--exclude='*tmp*' --exclude='*.densities*' --exclude='*.bas*' --exclude='*.mdciinp*' --exclude='*.hostnames'"
# 之前手工取回的 step（$P/server_runs/<node>/）视为已镜像、已推送：只做标记，不再传输
for N in $(nodes); do M=$P/server_mirror/$N; mkdir -p "$M"
  for f in $P/server_runs/$N/*/[0-9][0-9]_*/DONE; do [ -f "$f" ] || continue; d=${f#$P/server_runs/$N/}; d=${d%/DONE}; [ -f "$M/$d/DONE" ] || { mkdir -p "$M/$d"; echo "seeded from server_runs" > "$M/$d/DONE"; }; done
done
cycle(){
  N=$1; M=$P/server_mirror/$N; R=$RB/$N; SSH="$SSHB $(host_of $N)"; G=$(glob_of $N)
  # 1. list steps on the server: "<job>/<step> <state>" with state DONE | FAILED | RUN | WAIT
  list=$($SSH "cd ~/$SRV/jobs 2>/dev/null || exit 3; for d in $G; do [ -d \$d ] || continue; d=\${d%/}; s=WAIT; [ -f \$d/START ] && s=RUN; [ -f \$d/END ] && s=END; [ -f \$d/DONE ] && s=DONE; [ -f \$d/FAILED ] && s=FAILED; echo \"\$d \$s\"; done" 2>>"$LOG") || { log "ssh to $N failed (rc=$?); skip cycle"; return; }
  newdone=()
  while read -r d s; do
    [ -n "$d" ] || continue
    case $s in
      DONE)
        [ -f "$M/$d/DONE" ] && continue
        mkdir -p "$M/$d"
        if $SSH "cd ~/$SRV/jobs && tar cf - $RX '$d'" 2>>"$LOG" | tar -C "$M" -xf - 2>>"$LOG" && [ -f "$M/$d/DONE" ]; then
          newdone+=("$d"); log "mirrored DONE $N $d"
          j=${d%%/*}; $SSH "test -f ~/$SRV/jobs/$j/JOB_DONE" 2>/dev/null && touch "$M/$j/JOB_DONE"
        else log "mirror of $d failed"; fi ;;
      RUN)
        # running step: copy only the small text files, for visibility (cannot be used for a restart)
        mkdir -p "$M/$d"
        $SSH "cd ~/$SRV/jobs/$d && tar cf - START *.inp 2>/dev/null; true" 2>>"$LOG" | tar -C "$M/$d" -xf - 2>/dev/null
        $SSH "tail -c 200000 ~/$SRV/jobs/$d/*.out 2>/dev/null" > "$M/$d/RUNNING_tail.out" 2>/dev/null ;;
    esac
  done <<< "$list"
  [ ${#newdone[@]} -eq 0 ] && return
  [ $NOPUSH = 1 ] && { log "nopush: ${#newdone[@]} new step(s) mirrored, not pushed"; return; }
  # 2. copy the new finished steps into the repo (no .gbw, no temp files, nothing > 50 MB) and push
  cd "$REPO" || { log "no repo at $REPO"; return; }
  git pull --ff-only -q >>"$LOG" 2>&1 || { log "git pull failed; will retry next cycle"; for d in "${newdone[@]}"; do rm -f "$M/$d/DONE"; done; return; }
  for d in "${newdone[@]}"; do
    mkdir -p "$R/$d"
    tar -C "$M" -cf - --exclude='*.gbw' "${EXCL[@]}" "$d" | tar -C "$R" -xf -
    j=${d%%/*}; [ -f "$M/$j/JOB_DONE" ] && touch "$R/$j/JOB_DONE"
  done
  bad=$( (find "$R" -type f \( -name '*.gbw' -o -name '*tmp*' -o -name '*.densities*' -o -name 'account-proof.txt' -o -name 'cloud.json*' -o -name 'budget-policy.json' -o -name 'calibration_allocations.json' -o -name '*.pem' -o -name 'id_*' -o -size +50M \) || true) | wc -l | tr -d ' ')
  keys=$( (grep -rlE -- '-----BEGIN [A-Z ]*PRIVATE KEY-----|"private_key"[[:space:]]*:' "$R" 2>/dev/null || true) | wc -l | tr -d ' ')
  if [ "$bad" != 0 ] || [ "$keys" != 0 ]; then log "STOP: forbidden/big files=$bad keys=$keys in $R; nothing committed"; git reset -q; return; fi
  git add "$RSUB/$N"
  git diff --cached --quiet && { log "nothing new to commit"; return; }
  git commit -q -m "server $N: finished step(s) ${newdone[*]} (auto-mirror)" >>"$LOG" 2>&1
  if git push -q >>"$LOG" 2>&1 || { git pull --rebase -q >>"$LOG" 2>&1 && git push -q >>"$LOG" 2>&1; }; then log "pushed $(git log -1 --format=%h) for $N ${newdone[*]}"
  else log "push failed; commit kept locally, will push with the next one"; fi
}
log "start (interval ${INTERVAL}s, once=$ONCE, nopush=$NOPUSH)"
while :; do for N in $(nodes); do cycle "$N"; done; [ $ONCE = 1 ] && break; sleep $INTERVAL; done
log "stop"
