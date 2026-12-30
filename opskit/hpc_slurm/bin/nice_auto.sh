#!/bin/bash
# Queue ordering among OUR OWN pending jobs only (job names start with ${CF_PREFIX:-cf}_).
# If short jobs (stability checks / single points) are waiting without a dependency, long jobs get nice=${1:-4000} so the short ones start first.
# If no short job is waiting, the nice value only lowers our jobs against other users, so it is reset to 0.
# Cancels nothing, changes no limits, touches only jobs with our prefix.
P=${CF_PREFIX:-cf}; SHORT=${CF_SHORT_RE:-'_(stab|ustab|sp[a-z0-9]*)$'}   # which task-name suffixes count as short jobs
ns=$(squeue -h -u $USER -t PD -o "%j %r" | grep "^${P}_" | grep -v Dependency | cut -d" " -f1 | grep -c -E "$SHORT")
if [ "$ns" -ge 4 ]; then v=${1:-4000}; else v=0; fi
n=0
for id in $(squeue -h -u $USER -t PD -o "%i %j" | grep " ${P}_" | grep -v -E "$SHORT" | cut -d" " -f1); do
  scontrol update jobid=$id nice=$v && n=$((n+1))
done
echo short_waiting=$ns nice_set=$v jobs=$n
sleep 20
echo == top pending by priority: name cores reason priority
squeue -h -u $USER -t PD -o "%j %C %r %Q" | grep -v Dependency | sort -k4 -n -r | sed "s/${P}_//" | head -6
echo == state counts
squeue -h -u $USER -o %T:%r | sort | uniq -c
echo running_short=$(squeue -h -u $USER -t R -o %j | grep -c -E "$SHORT")
