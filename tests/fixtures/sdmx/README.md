Recorded 2026-12-20 (SDMX-CSV) and trimmed: ECB `HICP/M.U2.N.000000.4D0.ANR` (format=csvdata),
Eurostat `prc_hicp_minr/M.RCH_A.TOTAL.EA` (format=SDMX-CSV), Bundesbank
`BBSIS/D.I.ZST.ZI.EUR.S1311.B.A604.R10XX.R.A.A._Z._Z.A` (Accept: SDMX-CSV 1.0, English), ECB RTD
`RTD/M.S0.N.P_C_OV.A` with includeHistory=true (rows of two periods).

`rtd_hicp_delete.csv`: one period of `RTD/M.S0.N.P_C_OV.A` in the shape of the live answer of 2026-12-21 (Replace 2015-12-02, Delete with empty VALID_FROM and VALID_TO 2016-03-09, Replace 2016-04-20, Delete VALID_TO 2017-07-19).
