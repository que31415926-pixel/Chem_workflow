#!/bin/bash
# usage: submit.sh TASK NP MEM_GB HH:MM:SS [DEPJOBID[:DEPJOBID...]]   | locked; max 2 attempts per task; refuses when in flight or already verified
set -u; K=${CF_ROOT:-$HOME/cf_run}; P=${CF_PREFIX:-cf}; TASK=$1; NP=$2; MEM=$3; T=$4; DEP=${5:-}; DOPT=""; [ -n "$DEP" ] && DOPT="--dependency=afterok:$DEP --kill-on-invalid-dep=yes"
exec 9>$K/.lock; flock -w 30 9 || { echo "$TASK REFUSED lock"; exit 1; }
[ -f $K/inputs/$TASK/$TASK.inp ] || { echo "$TASK REFUSED no input"; exit 1; }
grep -qE "nprocs $NP " $K/inputs/$TASK/$TASK.inp || { echo "$TASK REFUSED nprocs mismatch"; exit 1; }
q=$(squeue -h -u $USER -n ${P}_$TASK -o %i) || { echo "$TASK REFUSED squeue failed (state UNKNOWN)"; exit 1; }
[ -n "$q" ] && { echo "$TASK REFUSED in flight $q"; exit 1; }
grep -qs OUTPUT_VERIFIED $K/results/$TASK/a*/STATE && { echo "$TASK REFUSED already verified"; exit 1; }
n=$(awk -F'\t' -v t=$TASK '$2==t' $K/ledger.tsv 2>/dev/null | wc -l); a=$((n+1)); [ $a -le 2 ] || { echo "$TASK REFUSED attempts exhausted"; exit 1; }
inuse=$(squeue -h -u $USER -t R,PD -o "%j %C" | awk -v p="^${P}_" '$1~p{s+=$2}END{print s+0}'); [ $((inuse+NP)) -le ${CF_MAX_CORES:-100000} ] || { echo "$TASK REFUSED core cap ($inuse)"; exit 1; }
mkdir -p $K/slurm
j=$(sbatch --parsable --account=${CF_ACCOUNT:?set CF_ACCOUNT} --job-name=${P}_$TASK --nodes=1 --ntasks=$NP --cpus-per-task=1 --mem=${MEM}G --time=$T --no-requeue $DOPT --output=$K/slurm/%x_%j.log $K/bin/job.sh $TASK $a $NP) || { echo "$TASK SBATCH_ERROR"; exit 2; }
printf "%s\t%s\t%s\t%s\t%s\t%sG\t%s\n" "$(date -u +%FT%TZ)" $TASK $a $j $NP $MEM $T >> $K/ledger.tsv; echo "$TASK attempt=$a job=$j"
