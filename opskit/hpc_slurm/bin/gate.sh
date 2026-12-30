#!/bin/bash
# usage: gate.sh FILE.out [INPUT_DIR]  -> prints "OK" or a comma list of problems. Science sanity gate: catches outputs that terminate normally but are physically wrong (wrong electron count, wrong spin, <S**2> far off, DLPNO on a DFT reference, unresolved instability).
o=$1; d=${2:-$(dirname $o)}; bad=""
nel=$(grep -m1 "Number of Electrons" $o | awk '{print $NF}')
na=$(grep "^N(Alpha)" $o | tail -1 | awk '{print $3}'); nb=$(grep "^N(Beta)" $o | tail -1 | awk '{print $3}')
mult=$(grep -m1 "Multiplicity           Mult" $o | awk '{print $NF}')
s2=$(grep "Expectation value of <S\*\*2>" $o | tail -1 | awk '{print $NF}')
e=$(grep "FINAL SINGLE POINT ENERGY" $o | tail -1 | awk '{print $NF}')
hf=$(grep -c "Density Functional     Method" $o)   # 0 = Hartree-Fock reference (no DFT grid, so no N(Alpha)/N(Beta) integration lines)
[ -n "$nel" ] && { { [ -n "$na" ] && [ -n "$nb" ]; } || [ "$hf" = 0 ]; } || bad="$bad,no_electron_count"
grep -qi "^!.*DLPNO" $d/*.inp 2>/dev/null && [ "$hf" != 0 ] && bad="$bad,dlpno_on_dft_reference"
[ -n "$na" ] && awk -v n=$nel -v a=$na -v b=$nb -v m=${mult:-1} 'BEGIN{d=a+b-n; if(d<0)d=-d; s=a-b-(m-1); if(s<0)s=-s; exit !(d>0.05||s>0.05)}' && bad="$bad,electron_count_or_spin(Na=$na,Nb=$nb,NEL=$nel,mult=$mult)"
if [ -n "$s2" ]; then
  if [ "${mult:-1}" = 3 ]; then awk -v s=$s2 'BEGIN{exit !(s<1.8||s>2.2)}' && bad="$bad,S2_triplet=$s2"
  elif [ "${mult:-1}" = 1 ]; then awk -v s=$s2 'BEGIN{exit !(s<-0.01||s>1.2)}' && bad="$bad,S2_singlet=$s2"
    [ -e $d/expect_bs ] && awk -v s=$s2 'BEGIN{exit !(s<0.1)}' && bad="$bad,expected_BS_got_S2=$s2"
    [ -e $d/expect_rks ] && awk -v s=$s2 'BEGIN{exit !(s>0.1)}' && bad="$bad,expected_closed_got_S2=$s2"
  fi
fi
[ -e $d/eref ] && [ -n "$e" ] && awk -v e=$e -v r=$(cat $d/eref) -v t=$(cat $d/etol 2>/dev/null || echo 0.5) 'BEGIN{x=e-r; if(x<0)x=-x; exit !(x>t)}' && bad="$bad,energy_far_from_reference($e)"
grep -q "wavefunction is unstable" $o && ! grep -q "wavefunction is stable" $o && bad="$bad,unstable_not_resolved"
[ -z "$bad" ] && echo OK || echo "${bad#,}"
