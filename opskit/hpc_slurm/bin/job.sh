#!/bin/bash
# usage (through submit.sh only): job.sh TASK ATTEMPT NP   | fresh scratch dir per attempt; results copied to home and hash-checked
set -u
TASK=$1; ATT=$2; NP=$3
K=${CF_ROOT:-$HOME/cf_run}; IN=$K/inputs/$TASK; W=${CF_SCRATCH:?set CF_SCRATCH}/$TASK/a$ATT; OUT=$K/results/$TASK/a$ATT
st(){ echo "$(date -u +%FT%TZ) $SLURM_JOB_ID $1" >> $OUT/STATE; }
mkdir -p $OUT; st RUNNING
[ -e $W ] && { st "FAILED:scratch_dir_exists"; exit 3; }
mkdir -p $W; cp $IN/* $W/; cd $W
for kind in geom gbw; do f=$IN/${kind}_from; [ -f $f ] || continue; up=$(cat $f); src=$(ls -d $K/results/$up/a* 2>/dev/null | tail -1)
  { [ -n "$src" ] && grep -q OUTPUT_VERIFIED $src/STATE; } || { st "FAILED:upstream_${kind}_not_verified:$up"; exit 7; }
  if [ $kind = geom ]; then cp $src/$up.xyz geom.xyz; else cp $src/$up.gbw start.gbw; fi || { st "FAILED:upstream_${kind}_missing:$up"; exit 7; }
  echo "${kind}_from $up $(sha256sum $( [ $kind = geom ] && echo geom.xyz || echo start.gbw))" >> from.txt; done
module purge >/dev/null 2>&1; module load ${CF_MPI_MODULE:?set CF_MPI_MODULE} || { st "FAILED:module"; exit 4; }
O=${ORCA_DIR:?set ORCA_DIR}; export PATH=$O:$PATH LD_LIBRARY_PATH=$O:$O/lib:${LD_LIBRARY_PATH:-} OMP_NUM_THREADS=1
{ hostname; lscpu | grep "Model name"; nproc; sha256sum $O/orca; mpirun --version | head -1; echo "np=$NP"; } > env.txt 2>&1
$O/orca $TASK.inp > $TASK.out 2> $TASK.err; echo "orca_rc=$?" >> env.txt
st FINISHED
for f in $TASK.inp $TASK.out $TASK.err env.txt from.txt geom.xyz $TASK.xyz $TASK.hess $TASK.gbw $TASK.opt $TASK.property.txt ${TASK}_trj.xyz; do [ -e $f ] && cp $f $OUT/; done
( cd $OUT; for f in *; do [ "$f" = STATE ] || [ "$f" = SHA256 ] || sha256sum $f; done > SHA256 ); ( cd $W; grep -v -E " STATE$" $OUT/SHA256 | sha256sum -c --quiet ) || { st "FAILED:copy_mismatch"; exit 5; }
bad=""
[ "$(grep -c 'ORCA TERMINATED NORMALLY' $TASK.out)" = 1 ] || bad="$bad,not_normal"
grep -qiE "SCF NOT CONVERGED|ORCA finished by error|aborting the run" $TASK.out && bad="$bad,error_text"
grep -q "FINAL SINGLE POINT ENERGY" $TASK.out || bad="$bad,no_energy"
if grep -qiE "^!.*opt" $TASK.inp; then grep -q "THE OPTIMIZATION HAS CONVERGED" $TASK.out || bad="$bad,opt_not_converged"; fi
if grep -qiE "^!.*freq" $TASK.inp; then grep -q "Final Gibbs free energy" $TASK.out || bad="$bad,no_thermo"; fi
g=$(bash $K/bin/gate.sh $TASK.out $IN); [ "$g" = OK ] || bad="$bad,GATE:$g"
[ -z "$bad" ] && st OUTPUT_VERIFIED || { st "FAILED:$bad"; exit 6; }
