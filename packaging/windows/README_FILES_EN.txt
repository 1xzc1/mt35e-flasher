Files for the Delphi/ACDelco MT35E 2.1 ECU (JY_FHWC_D06001_Z16XEP_x0900001)
===========================================================================

All files are 480 KiB (491 520 bytes), internal checksum recalculated, marker 0xDC.
Verify:  MT35E-CLI.bat checksum <file>
Verified on a real ECU on 02.01.2027 (Opel Meriva A Z16XEP, MT35E 2.1, x0900001): candidate
x0900001_e2_egr_off_fan108_105_480k.bin was flashed (31 02 = F401), the SPS tail was completed with finish
(3B 90/98/99 + 31 08), the post-check passed, the engine started. The other candidates
were not written to the ECU — checks and a backup are mandatory before writing (see README_RU/README_EN).

File                                         Contents                                            SHA-256
x0900001_safe_baseline_480k.bin              stock, byte-for-byte SPS                            ae8f800a752302ab2f6e2f29056af4303550316b5a6c177b4f1181e1df3db0a8
x0900001_egr_off_480k.bin                    EGR off (“Stage 1” without fuel/ignition timing)    19e95faae0223ec6fc5471afdf6a9ff952138ce822e6fa229025764f7137abdf
x0900001_egr_off_fan108_105_480k.bin         EGR off + fan 108/105→112/109→114/111               e31196788c7e59217b796d38f0f24ac24fda5670ece42a07b53d0b0c01fe8844
x0900001_e2_egr_off_480k.bin                 E2 + EGR off                                        b90572a93c33f407005f87300d46b891aff873a3c150576becea843b7c3e5e87
x0900001_e2_egr_off_fan108_105_480k.bin      E2 + EGR off + fan 108/105→112/109→114/111          ba97d2df425ff67c604da4f3c4e88fa39364032ec0605f771b0d40e2ca4b64b3

Explanation of changes:
- EGR off: zeroed 2 target EGR opening maps 0x724D0..0x725CE and 0x725CF..0x726CD (2×255 bytes,
  function 0xA0048B34) + zeroed EGR DTC masks: P0400 var 0x0a/0x0b/0x0c (0x72CA6/0x72CA8/0x72CAA)
  and P1405 var 0x01/0x02 (0x72CFC/0x72CFE); P0400 var 0 is already 0000 in stock.
- Fan: table H 0x73398..0x7339F (steps 1–4, [off,on]): 195/199 (105/108 °C), 200/204 (109/112 °C), 203/207 (111/114 °C), 203/207 (111/114 °C); stock was 199/203, 202/206, 205/209, 205/209. Tables L and X and the A/C path were not changed.
- E2: masks P0136 (3 variants), P0141, P0420: 0x72C6A/0x72C6C/0x72C6E/0x72C70/0x72CAC → 0000.
- Fuel, ignition timing, EGR mechanics (except maps), fan steps 2–4, tables L/X — unchanged.

Reports: E2_REPORT.md, EGR_OFF_REPORT.md, FAN_PATCH_REPORT.md.
