"""Free-energy contribution of one vibrational mode in the quasi-RRHO scheme (Grimme 2012; entropy interpolated between harmonic oscillator and free rotor, w0 = 100 cm-1; ZPE and thermal energy harmonic), at T = 298.15 K. Returns Hartree.
Used ONLY to put back soft modes that came out slightly imaginary (-50 < nu < 0 cm-1, methyl-type rotors): the mode is counted at |nu| ("inversion" convention, as in GoodVibes --invert / xtb). Bav is Grimme's fixed 1e-44 kg m^2, so this is an approximation to ORCA's own qRRHO (which uses the molecular average moment of inertia)."""
import math
h=6.62607015e-34; kB=1.380649e-23; c=2.99792458e10; R=8.314462618; EH=2625499.639  # J/mol per Hartree
def gmode(nu,T=298.15,w0=100.0,Bav=1e-44):
    nu=abs(nu); x=h*c*nu/(kB*T)
    zpe=0.5*h*c*nu*6.02214076e23; u=R*T*x/math.expm1(x)
    s_ho=R*(x/math.expm1(x)-math.log(1-math.exp(-x)))
    mu=h/(8*math.pi**2*c*nu); mup=mu*Bav/(mu+Bav)
    s_fr=R*(0.5+math.log(math.sqrt(8*math.pi**3*mup*kB*T/h**2)))
    w=1/(1+(w0/nu)**4); s=w*s_ho+(1-w)*s_fr
    return (zpe+u-T*s)/EH
def ginv(freqs,lo=-50.0,hi=0.0):   # hi was -10, which left modes in (-10,0) out of the free energy altogether (ORCA drops every imaginary mode); now every imaginary mode above lo is counted at |nu|
    """sum over slightly imaginary modes; None if any mode is below lo (a real saddle: not correctable)"""
    if any(f<lo for f in freqs): return None
    return sum(gmode(f) for f in freqs if f<hi)
if __name__=='__main__':
    for nu in (10,20,30,40,50): print(nu, round(gmode(nu)*627.509474,3),'kcal/mol')
