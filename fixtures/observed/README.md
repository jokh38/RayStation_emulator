# Observed-parameter fixtures

Synthetic patients whose equipment follows what RayStation showed for the clinic's scripts (2026-11-23/24), not
commissioning data: machine names, collimator ranges (G1 machines 0..360, G2 0..0), maximum scanning speed 20 m/s and
spot delivery time resolution 0.1 ms (minimum line scan length 0.2 cm), snout "Short" on G1, line-scanning layers on a
0.4 cm grid. `g1_ls_4dct.json`: a plan on an older version of G1_LS (deprecated), a planning CT whose CT imaging system
is an older commissioning (old conversion table), and a 4DCT group 00..90 sharing the planning CT's frame of reference.
All images, ROIs and doses are synthetic.
