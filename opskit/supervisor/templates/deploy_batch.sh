#!/bin/bash
# deploy_batch.sh -- 把一批新作业部署到一台服务器上的一条新 lane（模板：每批复制一份，用 sed 只改下面"每批要改"的几行）。
# 由执行 agent 运行；运行前它先核对本脚本的 sha256 与监督者记录的一致。
# 步骤：
#   1. 前置检查（CLEAR）：新作业目录、lane 列表都还不存在；要复用的旧作业存在、未认领、未完成、未启动。否则拒绝。
#   2. tar 上传本地准备好的 jobs/ 目录。
#   3. 服务器端对所有输入和调度脚本算 sha256，两侧 LC_ALL=C sort 后 diff，不一致就停（exit 4）。
#   4. 写 <lane>.list，确保 res_sampler 在跑，启动 lane_scheduler.sh；打印 list、lane 日志和 HEALTH.json。
# 部署前（由监督者完成，不在本脚本里）：内存预算 = 新作业 nprocs x maxcore 的最坏占用，
#   要求 当前 MemAvailable − 预算 >= MEM_MARGIN_GB（默认 40）；同时每台 rank 总数不超过上限。
# 从不删除任何东西。
set -u
# ---- 每批要改 ----
B=${CF_STAGE_DIR:?set CF_STAGE_DIR}   # 本地准备目录：$B/$sub/jobs/<job>/<NN_step>/<name>.inp
lane=LANE_NAME; sub=BATCH_DIR
NEW="job_a job_b"                     # 本批新作业
OLD=""                                # 已在服务器上、要并入本 lane 的旧作业（可空）
LIST_LINES=("job_a 80" "job_b 50")    # "<job> <priority>"，按启动顺序
HOST=${CF_HOST:?set CF_HOST}          # user@host
# ---- 以下不用改 ----
SRV=${CF_ROOT_REMOTE:-chemflow_srv}; KEY=${CF_SSH_KEY:-$HOME/.ssh/id_ed25519}
S="ssh -n -i $KEY -o BatchMode=yes -o ConnectTimeout=90 -o ServerAliveInterval=30 $HOST"
SI="ssh -i $KEY -o BatchMode=yes -o ConnectTimeout=90 -o ServerAliveInterval=30 $HOST"
T=$B/tmp_deploy; mkdir -p "$T"
echo "step1 $(date -u +%T)"
$S "cd ~/$SRV; r=CLEAR; for j in $NEW; do [ -e jobs/\$j ] && r=\"REFUSE \$j exists\"; done; for j in $OLD; do [ -d jobs/\$j ] || r=\"REFUSE \$j missing\"; [ -e jobs/\$j/.claim ] && r=\"REFUSE \$j claimed\"; [ -f jobs/\$j/JOB_DONE ] && r=\"REFUSE \$j done\"; ls jobs/\$j/*/START >/dev/null 2>&1 && r=\"REFUSE \$j started\"; done; [ -e $lane.list ] && r=\"REFUSE list exists\"; echo \"\$r\"" | tee "$T/${sub}_1.txt"
grep -qx CLEAR "$T/${sub}_1.txt" || { echo "stop: precondition"; exit 1; }
echo "step2 $(date -u +%T)"
(cd "$B/$sub" && COPYFILE_DISABLE=1 tar -cf - jobs) | $SI "cd ~/$SRV && tar xf -" || { echo "tar failed"; exit 2; }
echo "step3 $(date -u +%T)"
$S "cd ~/$SRV && find $(for j in $NEW $OLD; do printf 'jobs/%s ' "$j"; done) -type f ! -name '._*' -exec sha256sum {} \; | sort -k2; sha256sum run_job.sh lane_scheduler.sh res_sampler.sh" > "$T/${sub}_sha_raw.txt" || { echo "sha login failed"; exit 3; }
LC_ALL=C sort -k2 "$T/${sub}_sha_raw.txt" > "$T/${sub}_sha.txt"
# MANIFEST_<sub>.sha256：本地新输入的 sha256（路径写成 jobs/<job>/...）；OLD_<sub>.sha256：旧作业输入；SCRIPTS.sha256：三个服务器脚本
cat "$B/MANIFEST_$sub.sha256" "$B/OLD_$sub.sha256" "$B/SCRIPTS.sha256" | LC_ALL=C sort -k2 > "$T/${sub}_expect.txt"
diff "$T/${sub}_expect.txt" "$T/${sub}_sha.txt" || { echo "SHA MISMATCH"; exit 4; }
echo "sha256 identical (new + old inputs + scripts)"
echo "step4 $(date -u +%T)"
LIST=$(printf "'%s' " "${LIST_LINES[@]}")
$S "cd ~/$SRV; printf '%s\n' $LIST > $lane.list; p=\$(cat .res_sampler/pid 2>/dev/null); if [ -n \"\$p\" ] && kill -0 \$p 2>/dev/null; then echo \"res_sampler running \$p\"; else (nohup bash res_sampler.sh) >/dev/null 2>&1 </dev/null & fi; (nohup bash lane_scheduler.sh $lane) >/dev/null 2>&1 </dev/null & sleep 8; cat $lane.list; cat $lane.log; cat HEALTH.json"
echo "done $(date -u +%T)"
