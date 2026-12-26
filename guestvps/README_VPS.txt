XNFGUESTVPS - VPS / PTERODACTYL START GUIDE
============================================

MAIN FILE: main.py
------------------
  Local / VPS :  python main.py
  Pterodactyl :  PY_FILE = main.py
                 REQUIREMENTS_FILE = requirements.txt
                 SERVER_PORT = <allocation port>   (optional)

  App 0.0.0.0 par SERVER_PORT (ya PORT) par bind hota hai,
  dono na ho to 8080.

IMPORTANT
---------
Upload + Extract ke BAAD server RESTART karna zaroori hai.
Console me ye lines dikhein to naya build active hai:
  [MODE] full guest gen: guest_generator (prefix=XNF, bio=[B][C][I][00E5FF] YT XNF LIVE)
  [BOOT] XNF GENERATOR build 2026-12-20-guestgen-full-xnf | engine=guest_generator
  RUNNER: werkzeug threaded on 0.0.0.0:<port>

ENGINE
------
guest_generator.py  (as-is, bilkul edit nahi ki gayi)
  Poora process - koi step skip nahi:
    guest:register -> token grant -> MajorRegister -> MajorLogin ->
    GetLoginData -> Bio + 7-step Equip (avatar, character, emote,
    newbie roles, proficiency, signin rewards, bag show)
  Naam: XNF_XXXXX (prefix XNF)
  Bio : [B][C][I][00E5FF] YT XNF LIVE

LOGIN
-----
  admin_user: XNF
  admin_pass: XNF77GEN
  (config.json me sirf yehi rakha hai - baaki settings code defaults se)

NOTES
-----
- Engine file guest_generator.py edit mat karo.
- Container par threads 5-10 rakho.
- Shards: 10000 accounts per JSON file.
- Pehli run par instance/ folder (DB + accounts) khud banega.
