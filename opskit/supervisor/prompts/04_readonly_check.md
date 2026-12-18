# 4. 交给执行 agent 的只读检查

## 固定前缀（每次都原样带上）

```text
Run ONLY the command(s) below, exactly once, copied exactly. No extra connectivity tests.
Never connect to <禁止的主机>. Never delete, edit, or kill anything; never retry.
Do not wrap with `timeout`. Paste raw output in one code block, no interpretation.
```

为什么这么写：执行 agent 会"好心"地加连通性测试、重试，或者给命令套上 timeout 把长命令截断；它的解读也常常有误。只要原始输出，判定由监督者做。

## 命令 B：内存与健康（每轮）

```bash
for h in $HOSTS; do echo "===== mem $h $(date -u +%T)"; ssh -n -i $KEY -o BatchMode=yes -o ConnectTimeout=90 $h 'grep -E "MemTotal|MemAvailable|SwapTotal|SwapFree" /proc/meminfo; cd ~/chemflow_srv; cat HEALTH.json; echo; echo "-- watchdog"; tail -n 3 watchdog.log; dmesg 2>/dev/null | grep -i -c "out of memory"'; echo "rc=$?"; done
```

## 命令 C：作业状态（计算期间每轮）

```bash
for h in $HOSTS; do ssh -n -i $KEY -o BatchMode=yes -o ConnectTimeout=90 $h 'cd ~/chemflow_srv; for s in jobs/<job>/*/; do [ -d $s ] || continue; f=$(ls $s | grep -E "^(START|END|DONE|FAILED)" | tr "\n" " "); o=$(ls -t $s*.out 2>/dev/null | head -1); echo "## $s $f err_bytes=$(cat $s*.err 2>/dev/null | wc -c) cyc=$( [ -n "$o" ] && grep -c "GEOMETRY OPTIMIZATION CYCLE" $o)"; [ -n "$o" ] && grep -h -E "OPTIMIZATION HAS CONVERGED|FINAL SINGLE POINT|is unstable|is stable|Expectation value of <S\*\*2>|aborting|ERROR" $o | tail -3; done'; echo "rc=$?"; done
```

## 每轮还要核对的东西
- 在跑的 step 真的有计算进程（数 cwd 等于 step 目录的进程）。有 START、没 END、却没有进程，就是"早就停了没人发现"。
- `.err` 非空，或输出里有 error termination、segmentation、out of memory。
- 输出超过 6 小时没有新内容。
- 最后 35 分钟新出现的 DONE/FAILED。
- 本地镜像循环的日志最后几行（镜像是否卡住）。

## 计算结束后
只用一条健康命令：MemAvailable、SwapFree、HEALTH.json、watchdog 最后两行、计算进程数、`/proc/loadavg`、OOM 计数。

## 读输出时
- 最后的 rc=1 通常只是 `grep -c` 没找到匹配，不算失败。
- 执行 agent 的转录可能有笔误，关键数值对照镜像原件。
