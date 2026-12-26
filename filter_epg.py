"""Build my small EPG: primary source + extra sources that extend the days ahead.
Writes epg.xml.gz, report.txt and extra_channels.txt"""
import copy, difflib, gzip, json, os, re, shutil, sys, tempfile, time, urllib.parse, urllib.request, datetime as dt
import xml.etree.ElementTree as ET
from collections import defaultdict

PRIMARY = "https://epg.team/3.1.xml"
# sources used only to extend the days ahead (a source that fails is skipped and shown in report.txt)
EXTRAS = ["https://iptv-epg.org/files/epg-il.xml",
          "https://iptv-epg.org/files/epg-us.xml",
          "https://iptv-epg.org/files/epg-ca.xml",
          "http://iptv-content.rv77.pw/epg.xml.gz"]
OUT, REPORT, EXTRA_LIST = "epg.xml.gz", "report.txt", "extra_channels.txt"
KEEP_PAST_HOURS = 3
MAX_DAYS_AHEAD = 7
WANT_DAYS = 6.5        # channels that end earlier than this are listed as SHORT in report.txt
MERGE_GAP_SECONDS = 120

# YES channels: schedule only from the extra (Hebrew) sources; names used for matching
YES_DATA = "ch1148=IL: YES Movies Action HD;ch1149=IL: YES Movies Comedy HD;ch1150=IL: YES Movies Drama HD;ch1151=IL: YES Movies Kids HD;ch1158=IL: YES TV Action HD;ch1159=IL: YES TV Comedy HD;ch1160=IL: YES TV Drama HD;ch3030=IL: YES Plus Diamonds HD;ch1915=IL: YES Plus Cinema HD;ch4033=IL: YES Plus Love HD;ch4034=IL: YES Plus Dark HD;ch3174=IL: YES World Action HD;ch3175=IL: YES World Action 2 HD"
NAME_FALLBACK = dict(x.split("=") for x in YES_DATA.split(";"))
EXTRA_FIRST = set(NAME_FALLBACK)

# our channel name -> possible names in the extra sources (compared after normalising, word order ignored)
ALIAS_RAW = {
    "Sport 5": ["5sport"], "Sport 5 Plus": ["5plus"], "Sport 5 Live": ["5live"], "Sport 5 Gold": ["5gold"],
    "Sport 5 Stars": ["5stars"], "Sport 5 MAX": ["5max"], "Sport 5 4K": ["5sport 4k"],
    "Sport 1": ["ספורט 1"], "Sport 2": ["ספורט 2"], "Sport 3": ["ספורט 3"], "Sport 4": ["ספורט 4"],
    "Channel 12": ["קשת", "קשת 12", "ערוץ 12"], "Channel 13": ["רשת", "רשת 13", "ערוץ 13"],
    "Channel 11": ["כאן 11", "כאן"], "Channel 14": ["ערוץ 14"],
    "Channel 24": ["ערוץ החדשות 24", "חדשות 24"], "Kan Chinuchit 23": ["ערוץ חינוכית 23", "חינוכית 23"],
    "Humor Channel": ["ערוץ ההומור"], "Health Channel": ["ערוץ הבריאות"],
    "History": ["ערוץ ההיסטוריה"], "Travel Channel": ["ערוץ הטיולים"], "Food Channel": ["ערוץ האוכל"],
    "Good Life TV": ["החיים הטובים"], "Reality": ["ערוץ הריאליטי"], "Disney Channel": ["דיסני"],
    "Discovery Channel": ["דיסקברי"], "Nick": ["ניקלודיאון"], "Baby TV": ["בייבי"], "Hop": ["הופ!"],
    "Yam Tihoni": ["ים תיכוני"], "Yam Tihoni Plus": ["הערוץ הים תיכוני+"],
    "Turkish Drama Plus": ["ערוץ הדרמות הטורקיות+"], "Turkish Drama 2": ["2 ערוץ הדרמות הטורקיות"],
    "Turkish Drama 3": ["3 ערוץ הדרמות הטורקיות"], "Wiz": ["ערוץ WiZ"], "Nat Geo": ["National Geographic"],
    "Nat Geo Wild": ["NG WILD"], "Eurosport 1": ["EUROSPORT"], "Eurosport 2": ["EUROSPORT 2"],
    "YES Docu": ["yes דוקו"], "YES Israeli Cinema": ["yes קולנוע ישראלי"], "Bollywood": ["yesBollywood", "BollyShow"],
    "Luli": ["HOT Luli"],
}
DROP = {"hd", "fhd", "sd", "il", "channel", "tv", "the", "uk", "us", "ca", "cz"}

# Tennis Channel 1 is added by hand (no need to list it in channels.txt): id -> (display name, regex for its name in the extra source, part of the source URL)
EXTRA_ONLY = {
    "ch1623": ("US: Tennis Channel 1 HD", r"^(us\s*[:\-]\s*)?tennis\s*channel(\s*1)?(\s*hd)?(\.us)?$", "epg-us"),
    # Israeli "היסטוריה HD" (separate schedule from "ערוץ ההיסטוריה", which is ch1143): use tvg-id="hist_hd" in the m3u for the History FHD streams
    "hist_hd": ("IL: היסטוריה HD", r"^(il\s*[:\-]\s*)?היסטוריה\s*hd(\.il)?$", "epg-il"),
    # Israeli channels that the primary source does not carry but epg-il.xml does
    "2700": ("IL: Channel 98", r"^(il\s*[:\-]\s*)?ערוץ\s*98(\.il)?$", "epg-il"),
    "style_il": ("IL: The Style Channel", r"^(il\s*[:\-]\s*)?ערוץ\s*הסטייל(\.il)?$", "epg-il"),
    "vacation_il": ("IL: The Vacation Channel", r"^(il\s*[:\-]\s*)?ערוץ\s*הנופש(\.il)?$", "epg-il"),
    # MTV music channels (ids are the ones used in the m3u)
    "ch3896": ("IL: MTV Hits", r"^(il\s*[:\-]\s*)?mtv\s*hits(\.il)?$", "epg-il"),
    "ch3922": ("US: MTV Classic", r"^(us\s*[:\-]\s*)?mtv\s*classic(\.us)?$", "epg-us"),
    # Israeli music channel "מוזיקה il": its schedule exists only in the rv77 EPG (id 21505, same number as in the m3u stream)
    "21505": ("Music Channel [IL]", r"^music\s*channel\s*\[il\]$", "rv77"),
    # Israeli channels that epg-il.xml carries and that had no schedule in the m3u
    "entertainment-il": ("IL: HOT Entertainment", r"^(il\s*[:\-]\s*)?hot\s*entertainment(\.il)?$", "epg-il"),
    "game-show-il-hd": ("IL: Game Show Channel", r"^(il\s*[:\-]\s*)?ערוץ\s*השעשועונים(\.il)?$", "epg-il"),
    "the-design-channel-il-hd": ("IL: Design Channel", r"^(il\s*[:\-]\s*)?ערוץ\s*העיצוב(\.il)?$", "epg-il"),
    # added: channels that existed in the sources but were not built
    "classic_comedy_il": ("IL: Classic Comedy Channel", r"^classiccomedychannel\.il$", "epg-il"),
    "freetv-movies-thriller-il-hd": ("IL: FreeTV Movies Thriller", r"^freetvmoviesthriller\.il$", "epg-il"),
    "love_channel_il": ("IL: Love Channel", r"^lovechannel\.il$", "epg-il"),
    "hayeladim_il": ("IL: Aruch Hayeladim", r"^aruchhayeladim\.il$", "epg-il"),
    "turkish_dramas_il": ("IL: Turkish Dramas", r"^turkishdramas\.il$", "epg-il"),
    "lfc_il": ("IL: LFC TV", r"^lfc\s*tv\s*hd\s*\[uk\]$", "rv77"),
}
EXTRA_FIRST |= set(EXTRA_ONLY)   # Tennis Channel 1: drop the primary feed, use only the extra source
# Tennis Channel 1 and 2: put the tournament (first line of the description) in the title
# ---- Pultik guide: used only for channels that have less than THIN_DAYS ahead after all the other sources
# our channel id -> (channel id in the pultik guide = tvg-id in the pultik m3u, display name)
PULTIK_URL = "https://pultik.click/epg.xml"
PULTIK = {
    "ch427": ("dfac7e02-a85b-4f5f-afb6-b4ded88f380b", "IL: Channel 9"),
    "ch428": ("622c616b-72f1-4fcb-a1a0-19602225671f", "IL: Channel 11"),
    "ch429": ("1ae47a5a-2286-421a-8438-438746835c82", "IL: Keshet HD"),
    "ch430": ("729a488f-cbcb-4a3b-b053-a1deda398226", "IL: Channel 13"),
    "ch1119": ("ba4b0fba-1a87-4e30-b4a8-0507f4c358bb", "IL: Channel 14"),
    "ch2824": ("4a9d99e6-a98a-4f50-aefc-76c00ddd2b44", "IL: i24 news heb"),
    "ch1191": ("cb3389db-36d4-461d-832b-e73492fbdff2", "IL: Yam Tihoni"),
    "ch1164": ("1e1ea1f0-b4bb-487f-b96d-7f89ea4410e0", "IL: Yam Tihoni 2"),
    "ch1152": ("6ce9abca-8e19-4304-bd41-1fef22d10829", "IL: Yam Tihoni Plus"),
    "ch1121": ("dca7f9a3-ca11-4165-b9ab-c99dae1a9b06", "IL: Disney Channel"),
    "ch1162": ("eaa65529-c940-4397-9d66-52ec5e5ea7f7", "IL: Disney Junior"),
    "ch1118": ("539c22e5-33ff-4d85-8e37-d5ff29ad9b73", "IL: Baby TV"),
    "ch1184": ("b13bd04f-d941-4253-8d3c-d6d389f1f329", "IL: Junior"),
    "hayeladim_il": ("c2056130-78b2-4f33-bbf5-0e18363a54f8", "IL: Aruch Hayeladim"),
    "ch2625": ("b4b41be5-997e-4791-acb2-5e3e8203f037", "IL: YoYo"),
    "ch2626": ("6b535a5e-e237-4400-95f0-d68181c088f4", "IL: Logi"),
    "ch2627": ("21c854ef-e306-4b59-8054-a0fe6ca0c30c", "IL: Fomo"),
    "ch1189": ("006e5b9d-62b2-48ea-b4fd-672df5951602", "IL: Viva"),
    "ch1190": ("e0af3e79-8fe4-44a3-ad1b-b0b9f2cdf0d6", "IL: Viva Plus"),
    "ch1126": ("39f9fd3e-2e85-4d24-a85a-ab2e7321b0c9", "IL: National Geographic"),
    "ch1138": ("a020dd08-80a0-49b8-9571-12aec5c9913e", "IL: NatGeo Wild HD"),
    "ch1120": ("055aec60-9d24-4869-ab2b-09a2f845207d", "IL: Discovery Channel HD"),
    "ch2624": ("2312ad21-011a-4961-8a1b-1ef4e8ea590c", "IL: Animal Planet"),
    "ch1128": ("33faacd3-0245-47ca-85c0-2b37995a4972", "IL: Sport 1 HD"),
    "ch1129": ("b9f64412-a5aa-45d7-97c5-be0a2853e808", "IL: Sport 2 HD"),
    "ch1130": ("dd222774-6616-4f75-becd-9058e6736e88", "IL: Sport 3 HD"),
    "ch1131": ("4e5b63dc-53e0-47a4-a225-2c78ae16d176", "IL: Sport 4 HD"),
    "ch1132": ("26494e6b-54bc-4134-ac09-6db505dea85a", "IL: Sport 5 HD"),
    "ch2623": ("0a02cfd0-6342-4390-a3c3-a0b1b2cf5961", "IL: SPORT 5 MAX"),
    "ch2211": ("37022c96-7b1b-48d9-b70f-79be723617e4", "IL: Sport 5 4K"),
    "ch1134": ("ed8e48f3-ccf2-4aeb-a3e7-8830f4d340f7", "IL: Sport 5 plus HD"),
    "ch1155": ("e6566241-fd5d-4614-a321-8a14ffec1461", "IL: Sport 5 live HD"),
    "ch1135": ("baacf677-7fff-4825-848b-a1dab5da2ac3", "IL: Sport 5 Gold"),
    "ch1156": ("b3cb1e0c-b52d-4314-b061-825fe216154c", "IL: Sport 5STARS HD"),
    "ch2628": ("3bd4ba44-494a-45c6-bdfa-c4becadbd4da", "IL: Sport 6"),
    "ch1186": ("39e5fd4a-691f-4255-900b-c53ec3d22cee", "IL: ONE HD"),
    "ch1145": ("5cc2f277-27e2-40ca-a25e-326a6e83408a", "IL: ONE 2 HD"),
    "ch1195": ("2549d795-358d-4e15-ad93-8b7cb5136293", "IL: ONE Doco"),
    "ch2629": ("9177f014-b1bd-4073-a74a-1d66b68bba31", "IL: Edge Sport"),
    "ch2496": ("78eef391-f534-4010-adcc-801dfbdea9bb", "IL: Eurosport 1 HD"),
    "ch2497": ("6573d46f-96b4-4e1f-9f65-ae93d5b1018d", "IL: Eurosport  2 HD"),
    "ch1124": ("8e1b3119-81df-4b8e-ac13-e6d471c17ae3", "IL: Food Network HD"),
    "ch2630": ("f616037f-1a54-418b-a062-9bb6792cca62", "IL: Foody"),
    "ch2631": ("f269ef6b-b581-4195-9031-fa52d6144584", "IL: Home Plus HD"),
    "ch1136": ("4ed6785a-5d50-483c-87a9-9f1d29b86931", "IL: Travel"),
    "ch2632": ("8a0cd4e0-8763-4a40-b1ca-2d60c67b6b85", "IL: TLC"),
    "ch2498": ("59011fda-0ef5-4df3-8d73-c8899b33ab12", "IL: Ego Total"),
    "turkish_dramas_il": ("633c286b-1dec-468a-b3a0-678d99bf71b7", "IL: Turkish Dramas HD"),
    "hist_hd": ("5373fa69-8f55-40c6-bdfe-7e600d5d57ef", "IL: History"),
    "ch1188": ("e32dd63c-0969-4ed1-ab45-6b3afb30985a", "IL: Viva Premium"),
    "ch2029": ("a965cde9-053d-438e-b5fa-14435fdc6649", "IL: Turkish Dramas 2"),
    "ch2611": ("17a0758b-dede-474a-b5ac-cd6133d27c7d", "IL: Turkish Dramas 3"),
    "ch2028": ("b2a81720-5f3d-4d85-8646-10f693760e06", "IL: Turkish Drama +"),
    "ch1161": ("a5e5fb78-779f-4b87-b02d-58eb4f18031d", "IL: HOT Cinema 1"),
    "ch2633": ("50226e03-b110-438c-bf2c-97ec511bc978", "IL: HOT Cinema 1 (rus)"),
    "ch1172": ("0812657d-4880-429a-988f-26ad807b7b0f", "IL: HOT Cinema 2"),
    "ch2634": ("134fc86c-208d-48f7-ad2a-f388b550206a", "IL: HOT Cinema 2 (rus)"),
    "ch1140": ("3c755820-494e-4322-b949-b99b2908477b", "IL: HOT Cinema 3"),
    "ch2635": ("1013704c-b1a2-46ed-bab4-171b0d907969", "IL: HOT Cinema 3 (rus)"),
    "ch1192": ("025555d7-9f4b-4550-9a3a-ceb327d3874c", "IL: HOT Cinema 4"),
    "ch2636": ("3710a975-5dd1-494d-87e5-1a4e9a0438dd", "IL: HOT Cinema 4 (rus)"),
    "ch1147": ("6cc1b4f7-56c3-4730-8eab-cb5fb31bd955", "IL: HOT 3 (test)"),
    "ch1174": ("4268daca-64ec-4861-bb66-a3d8b1b4d7ac", "IL: HOT Comedy Central"),
    "ch1175": ("2dd1a3d7-9c14-43e1-a9b0-b7efbe7c3366", "IL: HOT HBO"),
    "ch1170": ("a1223eee-fbf6-4946-b764-847c4adc7039", "IL: LULI"),
    "ch2637": ("71863a58-2c06-46e8-b84e-27c1ed6957b7", "IL: Nick Jr"),
    "ch1185": ("92d96fd9-1e13-448e-b69b-7776b52cf433", "IL: Nickelodeon"),
    "ch2500": ("9e78a058-74bc-41a3-b9f3-75d7f6aaf72d", "IL: TeenNick"),
    "ch1154": ("f7f47567-3245-457a-9a9d-cdc71a72a6bc", "IL: Hop"),
    "ch1167": ("675edf21-cc31-4768-95af-12037707ee71", "IL: Star Channel"),
    "ch1171": ("47586996-89da-4788-84fd-b33474729307", "IL: Hinuhit"),
    "ch1141": ("248856cb-9dde-4e73-aeb0-5dadb7454be4", "IL: Good Life"),
    "ch1176": ("5973a2bd-e544-4923-b847-7e3f755d6f65", "IL: Health"),
    "ch1144": ("227fccb2-445d-44f7-b14a-807de8cefa77", "IL: HOT 8"),
    "ch1178": ("282d0709-e5b4-4ebb-9010-0a50788de762", "IL: Humor"),
    "ch1173": ("fbfc506b-5349-4ae1-b49b-7c03e92a1c0c", "IL: HOT Real"),
    "ch1153": ("27f12dca-b69c-4c5e-99bc-4b763d06f688", "IL: HOT Cinema Family"),
    "ch1133": ("6e28f318-c062-49cd-ac70-fdf6f07ebdfc", "IL: HOT Cinema Israeli"),
    "ch1139": ("463f8763-f46f-4f4c-beeb-6fccff49a1a8", "IL: HOT Zone"),
    "ch2638": ("a9db00d2-79bd-4d31-a673-52e089d26729", "IL: HOT Zone (rus)"),
    "ch2613": ("382ee996-2483-452e-90bd-c5a2a136b429", "IL: HOT Senior"),
    "entertainment-il": ("e25dc079-c062-439b-852d-c8fec9bbab32", "IL: Hot Entertainment"),
    "ch2614": ("ecdb59d9-923a-4f2e-b158-f568f6210995", "IL: Hot Buzz"),
    "ch1160": ("26c8177c-0662-418b-be47-92bdcb3b22e4", "IL: YES DRAMA"),
    "ch1159": ("972dc6e6-1f31-4796-9816-ee651c637e42", "IL: YES COMEDY"),
    "ch1137": ("0af7f9a0-557f-47ad-9688-b09de3118906", "IL: YES DOCO"),
    "ch1151": ("b4faca14-2081-4ae8-a083-3063dc4b263a", "IL: YES Movies Kids"),
    "ch2030": ("076ba929-b0f3-4b9d-a0da-f8b460967b82", "IL: YES Israeli Cinema"),
    "ch1158": ("8cdd9da6-580a-48e5-b0f3-491d0c077dd4", "IL: YES ACTION"),
    "ch1150": ("c7250048-6b22-41ac-89dc-197f89a6b61f", "IL: Yes Movies Drama"),
    "ch1149": ("642e3a68-71e6-4627-9f3c-2c723482b43f", "IL: Yes Movies Comedy"),
    "ch1148": ("2d6818aa-ed7e-4263-9477-f84267f878b5", "IL: YES Movies Action"),
    "ch4033": ("5ba92a12-950c-47df-b620-ddafc194f682", "IL: Yes Love"),
    "ch4034": ("df6709c1-c88d-4625-86aa-ef3fa93f9d77", "IL: Yes Dark"),
    "ch1122": ("224cd9a7-c139-4ce8-b882-6092bf823824", "IL: E!"),
    "ch1146": ("b820727d-1ece-4d90-855f-77a67a5d28c9", "IL: Viva Vintage"),
    "ch1182": ("496c88e1-acc0-4e20-b6b5-1ad9069584a4", "IL: Reality"),
    "ch1193": ("5ca4c5a4-53b8-4f0c-b6bd-9b487629b810", "IL: Free Movies Comedy"),
    "ch2533": ("d0a9e1ee-085f-4647-b8e9-8f5ff92182e7", "IL: Free Series Global"),
    "ch2534": ("2e9f603c-2b1f-43a0-9dcf-490326058d78", "IL: Free Movies Drama"),
    "ch2535": ("9114221f-cfeb-4e9c-a5e1-4bdd4b512535", "IL: Free Movies Horror"),
    "ch2536": ("50d3a3cd-f7b8-4d96-997d-b0b209f55c9a", "IL: Free Movies Romantic"),
    "ch2537": ("17d550cb-e082-46af-98d9-ae4ab565c84d", "IL: Free Movies Action"),
    "ch2538": ("f734bde0-5d30-4316-b14d-89d4999ee12e", "IL: Free Israeli Movies"),
    "ch2617": ("e9362ac0-09ae-499f-b435-ad49721f6616", "IL: Free Movies Family"),
    "ch1142": ("4fcc729d-2667-4033-b441-8148ca9c994a", "IL: 24"),
    "ch2499": ("cf2fe7e4-236a-4579-85ae-898dc6328a9c", "IL: Cellcom Israel"),
    "cellcom_rus_il": ("bd651b13-10aa-4f0f-b39a-f22596507f90", "IL: Cellcom Rus"),
    "cellcom_yeladim_il": ("57636eac-8416-4e0a-b733-e8b75d17e8cb", "IL: Cellcom Yeladim"),
    "cellcom_sratim_il": ("867fe4d5-002d-412c-aff3-15d1f8cdc791", "IL: Cellcom Sratim"),
    "ch2543": ("c5570291-4c6d-4ea4-850c-65aaaed03e80", "IL: Doco"),
    "ch2544": ("5a58df9b-fba1-4ab8-8c55-2e199c474046", "IL: Erez Nehederet"),
    "ch2545": ("66753f8b-63e4-4af1-84cc-adb03565b05e", "IL: Savri"),
    "ch2539": ("b0a12977-30f4-4b6f-92f7-b3c55f597236", "IL: Imagin Drama"),
    "ch2540": ("9416dfac-a7da-4083-b709-27181c0cd5dc", "IL: Imagin Comedy"),
    "ch2541": ("79e0fd22-a348-4779-81cf-4c9036a51acf", "IL: Imagin Lifestyle"),
    "ch2542": ("a8cf866b-b905-497a-b452-3e07394d382a", "IL: Imagin Cooking"),
    "ch2616": ("9de1414a-8b6c-42c5-b60f-716e90047ad4", "IL: Bollywood"),
    "lfc_il": ("cdcc1228-114c-461b-818d-a394b807479b", "IL: LFC TV"),
    "ch2643": ("bae2b98a-2915-4064-9ce1-178ac27be08b", "IL: Zoom"),
    "ch2644": ("7ca6b3c4-7db8-404a-9714-9bf136f4ef53", "IL: Zoom Toon"),
    "ch2645": ("c83870bd-313a-4d5b-a92c-e33f7c2d0e30", "IL: Jim Jam"),
    "ch2031": ("6b532e14-a159-42b6-8c80-970450b64d6d", "IL: WIZ"),
    "ch2646": ("3008a5c4-84fb-40b7-bd79-891ff1644bfd", "IL: Yalduti"),
    "ch1181": ("006291f8-b21a-4c19-ae0e-4be94bed8d3a", "IL: Mekan"),
    "ch2935": ("829b5aea-4c14-4c18-ba17-5e5ca2c4e03d", "IL: Aruch Sdarot Hahodiot 2"),
    "ch4051": ("dd3f9e14-12dd-4276-8000-cffdf7aac21c", "IL: Aruch Hagiborim"),
    "ch4054": ("5e81ab3f-031e-4faf-b214-ffcbcbdc8d5b", "IL: Aruch Pehsa Amiti"),
    "ch2087": ("ceec2d54-004a-4522-9d0a-0ac69078fac7", "IL: Free TV Teva"),
    "ch2086": ("8a333c08-5e6f-4e90-bfba-bd5a143c9b2d", "IL: Free TV Karaoke"),
    "ch1183": ("1bc39f49-d529-4b0d-8884-3065ba2d3a72", "IL: Free TV Comedy 2"),
    "ch1915": ("2b3f907c-e1e6-42b3-99f8-a1b583cbfb9d", "IL: Yes Plus Cinema"),
    "ch3030": ("b005e249-dfbd-4750-a496-0546e735a192", "IL: Yes Diamonds"),
    "ch2003": ("6684aba6-1423-4dae-a3ec-32caaf6a1af6", "IL: Hop Pele"),
    "ch3174": ("cc3c2543-a874-4958-a103-152dbd683ffa", "IL: World Action"),
    "ch3175": ("e6eea4db-fe9b-4317-9a0f-4371c9261832", "IL: World Action 2"),
    "ch3224": ("0d63cbd1-7f73-4b3c-96d8-7688c7f33111", "IL: Free TV Movies 10 Stars"),
    "ch2641": ("79fe4884-9514-41b8-837c-f50551a49e59", "IL: Spanish Drama Channel 1"),
    "ch3133": ("ae3a3c79-a7a8-4174-af3e-fee04776421c", "IL: Spanish Drama Channel 2"),
    "ch3908": ("38d905ae-6479-4dcf-ad5e-a92f9b7999ce", "IL: Dramot Youmiyout"),
    "ch4035": ("9f69f04a-d98d-48b1-a78e-7b16a881acf2", "IL: Beautyz"),
    "ch4036": ("e6d93528-ea0e-4002-afd7-3cddd0c24aea", "IL: Bama Israelit"),
    "cellcom_comedy_il": ("97c90785-78b0-4717-98be-21d099d8144d", "IL: Cellcom Comedy Movies"),
    "ch2495": ("deab68c9-a95c-474b-a028-fe0bc5255081", "IL: Cellcom Action Movies"),
    "cellcom_drama_il": ("4e6ebdb4-2e75-4b0e-87de-5e87963636d2", "IL: Cellcom Drama Movies"),
    "cellcom_family_il": ("cdb89c15-575f-4abd-9ef4-74bc8ae2944f", "IL: Cellcom Family Movies"),
    "ch2639": ("d1b26400-2ce6-457f-bdfa-fc3e555e961f", "IL: Cellcom Sdarot"),
    "ch2640": ("0470a81d-c3c3-4213-870b-e40f9cb0d22f", "IL: Cellcom Doco"),
    "cellcom_kids_il": ("956f5022-14c7-4a30-a6c7-a884872d954a", "IL: Cellcom Kids"),
}

PEEK = ("ch1143", "hist_hd")   # channels whose next 12 hours are listed at the end of report.txt
RETITLE = {"ch1623", "ch1624"}
GENERIC_TITLES = {"tennis today", "tennis today live", "second serve"}

def retitle(el):
    t, d = el.find("title"), el.find("desc")
    if t is None or d is None or not (d.text or "").strip():
        return
    if re.match(r"^tennis\s*channel(\s+live)?$", (t.text or "").strip(), re.I) and re.search(r"stories of the day", d.text, re.I):
        t.text = "Tennis Stories of the Day"   # the daily studio show: no tournament, give it a clear name
        return
    parts = [x.strip() for x in d.text.strip().split("\n", 1)]
    if len(parts) < 2 or not parts[0]:
        return
    first, rest = parts
    title = (t.text or "").strip()
    if first.lower() in title.lower():
        return
    cc = re.match(r"^center\s*court(\s+live)?\s*:?$", title, re.I)
    if cc:   # "Center Court" / "Center Court Live": drop the name, keep "Live" only when it is live
        is_live = bool(cc.group(1)) and not re.search(r"\blive\b", first, re.I)
        new_title = f"Live {first}" if is_live else first
    elif title.lower() in GENERIC_TITLES:
        new_title = f"Live: {first}" if title.lower().endswith("live") and not re.search(r"\blive\b", first, re.I) else first
    else:
        new_title = f"{title}: {first}"
    t.text = new_title
    d.text = rest if rest and rest.lower() != title.lower() else first

# ---- English translation of the German Sky Sport Tennis schedule (title / sub-title / description)
# Only the channels listed here are touched. If translating fails the original text is kept, so the EPG is never broken by it.
# Two free services are tried in turn (Google first, then MyMemory); long descriptions are cut into sentences and translated piece by piece.
TRANSLATE = {"ch1877", "ch492"}   # ch1877 = Sky Sport Tennis (German), ch492 = Bridge TV Classic (Russian)
TRANSLATE_CACHE = "translation_cache.json"
_tcache = {}
_tstats = {"new": 0, "cached": 0, "failed": 0, "fails_in_row": 0, "errors": []}

def _load_tcache():
    try:
        _tcache.update(json.load(open(TRANSLATE_CACHE, encoding="utf-8")))
    except Exception:
        pass

def _save_tcache():
    if not _tcache:
        return
    try:
        json.dump(_tcache, open(TRANSLATE_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass

def _google(txt):
    """free Google endpoint (POST, so long texts are fine); language auto-detected, English stays English"""
    data = urllib.parse.urlencode({"client": "gtx", "sl": "auto", "tl": "en", "dt": "t", "q": txt}).encode("utf-8")
    req = urllib.request.Request("https://translate.googleapis.com/translate_a/single", data=data,
                                 headers={"User-Agent": "Mozilla/5.0"})
    res = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8"))
    return "".join(seg[0] for seg in res[0] if seg and seg[0])

def _mymemory(txt):
    """second service, used when Google refuses (max ~500 characters per request)"""
    url = "https://api.mymemory.translated.net/get?langpair=Autodetect|en&q=" + urllib.parse.quote(txt)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    res = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8"))
    out = (res.get("responseData") or {}).get("translatedText") or ""
    if str(res.get("responseStatus")) != "200" or "MYMEMORY WARNING" in out.upper():
        raise RuntimeError("mymemory: " + out[:60])
    return out

PROVIDERS = [_google, _mymemory]

def _chunks(txt, limit=450):
    """split into pieces of at most `limit` characters, on sentence / line ends where possible"""
    parts, cur = [], ""
    for sent in re.split(r"(?<=[.!?\n])\s+", txt):
        if len(cur) + len(sent) + 1 <= limit:
            cur = (cur + " " + sent).strip()
        else:
            if cur: parts.append(cur)
            while len(sent) > limit:
                parts.append(sent[:limit]); sent = sent[limit:]
            cur = sent
    if cur: parts.append(cur)
    return parts

def _translate_piece(piece):
    for provider in PROVIDERS:
        for attempt in range(3):
            try:
                out = provider(piece).strip()
                if out:
                    time.sleep(0.3)
                    return out
            except Exception as e:
                if len(_tstats["errors"]) < 4:
                    _tstats["errors"].append(f"{provider.__name__}: {type(e).__name__} {str(e)[:60]}")
                time.sleep(1 + attempt)
    return None

def translate_text(txt):
    txt = (txt or "").strip()
    if not txt:
        return txt
    if txt in _tcache:
        _tstats["cached"] += 1
        return _tcache[txt]
    if _tstats["fails_in_row"] >= 6:          # both services are down/blocked: stop trying, keep the originals
        _tstats["failed"] += 1
        return txt
    outs = []
    for piece in _chunks(txt):
        o = _translate_piece(piece)
        if o is None:
            _tstats["failed"] += 1; _tstats["fails_in_row"] += 1
            return txt                         # not cached: it will be tried again next run
        outs.append(o)
    result = " ".join(outs)
    _tcache[txt] = result
    _tstats["new"] += 1; _tstats["fails_in_row"] = 0
    return result

def translate_el(el):
    for tag in ("title", "sub-title", "desc"):
        c = el.find(tag)
        if c is not None and (c.text or "").strip():
            c.text = translate_text(c.text)
            if c.get("lang"):
                c.set("lang", "en")

# ---- When an extra source cannot be downloaded (e.g. iptv-epg.org answered 403 to the GitHub runner), the channels that depend on it
# would end up empty. Then the programmes of the PREVIOUS epg.xml.gz are used for the parts that are now missing (never over real data).
PREVIOUS = "https://raw.githubusercontent.com/yorai123/my-epg/main/epg.xml.gz"

def load_previous(ids, lo, hi, local):
    for src in (local, PREVIOUS):
        try:
            if src.startswith("http") or os.path.exists(src):
                pprogs = read_source(to_file(src), lambda c, n: False, lambda c: c in ids, lo, hi)[1]
                if pprogs:
                    return pprogs, src
        except Exception:
            continue
    return {}, None

def history_sources(limit=40):
    """URLs of the previous versions of epg.xml.gz in this repo's git history (newest first), so that a broken build
    that was already committed (empty channels) can never poison the carry-over: we walk back to a version that has the data."""
    repo = os.environ.get("GITHUB_REPOSITORY", "yorai123/my-epg")
    hdr = {"User-Agent": "epg-builder", "Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        hdr["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    url = f"https://api.github.com/repos/{repo}/commits?path={OUT}&per_page={limit}"
    data = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=60).read().decode("utf-8"))
    return [(c["sha"][:7], f"https://raw.githubusercontent.com/{repo}/{c['sha']}/{OUT}") for c in data]

# ---- Channels whose primary feed sometimes loses the near-term part of the schedule (HOT 8 and HOT Cinema 1 on 23.11:
# the programmes from "now" until the evening were missing). The holes are filled, in this order, from the listed other ids of the same
# build (ch2633 is the identical "(ru)" feed of HOT Cinema 1) and then from the extra sources (ids as listed in extra_channels.txt).
# Real data is never overwritten: only the uncovered parts are filled.
GAP_FILL = {
    "ch1144": {"same_build": [],         "extra": ["HOT8.il", "20489", "20490"]},
    "ch1161": {"same_build": ["ch2633"], "extra": ["HOTCinema1.il", "20482"]},
}

# ---- Music IL (id 21505) runs the same schedule every day, but its source (rv77) often has a day with no data ("No data").
# For the channels in LOOP_FILL the holes are filled with the same time of day taken from a day that the source does deliver.
# Real data is never overwritten: only the uncovered parts are filled. Needs one continuous run of >= 24h in the source, else nothing is changed.
LOOP_FILL = {"21505"}

THIN_DAYS = 3.0          # a channel with less than this many days ahead is topped up from earlier builds (git history)
HEBREW_ONLY = {"ch1128"}  # Sport 1 IL: carried-over programmes must have a Hebrew title (earlier builds contain German Sport1 data)

def _setch(el, cid):
    el = copy.deepcopy(el); el.set("channel", cid); return el

def _carry_ok(cid, el):
    return cid not in HEBREW_ONLY or bool(re.search(r"[\u0590-\u05ff]", text_of(el, "title")))

def loop_fill(items, lo, hi, min_piece=dt.timedelta(minutes=5)):
    """items: sorted [(start, stop, el)]. Returns (items + filled pieces, number of pieces added)"""
    if not items:
        return items, 0
    runs, cur = [], [items[0]]
    for it in items[1:]:
        if it[0] == cur[-1][1]:
            cur.append(it)
        else:
            runs.append(cur); cur = [it]
    runs.append(cur)
    day = dt.timedelta(hours=24)
    good = [r for r in runs if r[-1][1] - r[0][0] >= day]
    if not good:
        return items, 0
    run = max(good, key=lambda r: r[0][0])           # the newest continuous run of at least 24h
    t0 = run[0][0]
    tpl = []
    for s, e, el in run:
        if s - t0 >= day:
            break
        tpl.append((s - t0, min(e - t0, day), el))
    covered = [(s, e) for s, e, _ in items]
    added = []
    k0 = int((lo - t0).total_seconds() // 86400) - 1
    k1 = int((hi - t0).total_seconds() // 86400) + 1
    for k in range(k0, k1 + 1):
        base = t0 + k * day
        for off_s, off_e, el in tpl:
            S, E = base + off_s, base + off_e
            if E <= lo or S >= hi:
                continue
            S, E = max(S, lo), min(E, hi)
            pieces = [(S, E)]
            for cs, ce in covered:                   # cut away what the source already covers
                nxt = []
                for ps, pe in pieces:
                    if ce <= ps or cs >= pe:
                        nxt.append((ps, pe))
                    else:
                        if ps < cs: nxt.append((ps, cs))
                        if ce < pe: nxt.append((ce, pe))
                pieces = nxt
            for ps, pe in pieces:
                if pe - ps >= min_piece:
                    added.append((ps, pe, copy.deepcopy(el)))
    return merge_programmes(items + added), len(added)

def load_ids(path="channels.txt"):
    return {l.strip() for l in open(path, encoding="utf-8") if l.strip()}

def parse_time(s):
    s = s.strip()
    base = dt.datetime.strptime(s[:14], "%Y%m%d%H%M%S")
    tz = dt.timezone.utc
    if len(s) > 14:
        off = s[14:].strip()
        if off and off[0] in "+-" and len(off) >= 5:
            sign = 1 if off[0] == "+" else -1
            tz = dt.timezone(sign * dt.timedelta(hours=int(off[1:3]), minutes=int(off[3:5])))
    return base.replace(tzinfo=tz)

def fmt_time(t):
    return t.strftime("%Y%m%d%H%M%S %z")

def norm_key(name):
    s = re.sub(r"\[.*?\]|\(.*?\)", " ", name.lower().replace("+", " plus "))
    s = re.sub(r"^\s*(il|uk|us|ca|cz)\s*:", "", s)
    words = [("sport" if w == "sports" else w) for w in re.sub(r"[^a-z0-9\u0590-\u05ff]+", " ", s).split()]   # "TNT Sports 1" == "TNT Sport 1"
    words = [w for w in words if w not in DROP]
    return "".join(sorted(words))

# ---- Country guard: norm_key drops "IL:" / "[IL]" / ".il", so "Sport 1 HD [IL]" collided with the GERMAN "Sport 1 HD" and
# the candidate that reaches furthest (the German one) was used -> Sport 1 showed German teleshopping. Now the country must agree.
CC = {"il", "uk", "us", "ca", "cz", "hk", "de", "pl", "ru", "ua", "ro", "tr"}
def country_of_ours(name):
    m = re.match(r"^\s*([A-Za-z]{2})\s*:", name or "")
    return m.group(1).lower() if m and m.group(1).lower() in CC else None

def country_of_extra(ecid, enames):
    for n in enames:
        m = re.search(r"\[([A-Za-z]{2})\]\s*$", n or "")
        if m and m.group(1).lower() in CC: return m.group(1).lower()
        m = re.match(r"^\s*([A-Za-z]{2})\s*[-:]\s", n or "")
        if m and m.group(1).lower() in CC: return m.group(1).lower()
    m = re.search(r"\.([a-z]{2})$", ecid or "")
    if m and m.group(1) in CC: return m.group(1)
    if any(re.search(r"[\u0590-\u05ff]", n or "") for n in enames): return "il"
    return None

def country_filter(cid_name, cands, ech):
    """same-country candidates win; untagged ones only if there is no same-country one; other countries are dropped"""
    mine = country_of_ours(cid_name)
    if not mine: return cands
    same, untagged = [], []
    for e in cands:
        c = country_of_extra(e, ech[e][0] if e in ech else [])
        if c == mine: same.append(e)
        elif c is None: untagged.append(e)
    return same or untagged

DEBUG_MATCH = {"ch1128", "ch1129", "ch1130", "ch1131", "ch2628", "ch233", "ch236", "ch334", "ch2002", "ch1498", "ch335"}   # Sport 1-4/6, TNT, Sky Tennis: matching is listed in report.txt
ALIAS = {}
def _build_alias():
    for k, vs in ALIAS_RAW.items():
        ALIAS.setdefault(norm_key(k), []).extend(norm_key(v) for v in vs)

def to_file(src):
    """download (or copy) a source into a temp file and return its path (handles .gz)"""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xml")
    if src.startswith("http"):
        hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                "Accept": "application/xml,text/xml,application/gzip,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.9",
                "Referer": src.split("/files/")[0] + "/"}
        raw, err = None, None
        for attempt in range(3):               # a 403 / 5xx from a busy source is often temporary: wait and try again
            try:
                raw = urllib.request.urlopen(urllib.request.Request(src, headers=hdrs), timeout=300)
                break
            except Exception as e:
                err = e
                if getattr(e, "code", None) == 403 and attempt >= 1: break   # a real block (GitHub runner IP), waiting longer does not help
                if attempt < 2: time.sleep(20 * (attempt + 1))
        if raw is None:
            raise err
    else:
        raw = open(src, "rb")
    head = raw.read(2)
    class Chain:
        def __init__(self, first, rest): self.first, self.rest = first, rest
        def read(self, n=-1):
            if self.first:
                d, self.first = self.first, b""
                return d + (self.rest.read(n - len(d)) if n and n > 0 else self.rest.read())
            return self.rest.read(n)
    c = Chain(head, raw)
    src_stream = gzip.GzipFile(fileobj=c) if head == b"\x1f\x8b" else c
    shutil.copyfileobj(src_stream, tmp, 1024 * 1024)
    tmp.close()
    return tmp.name

def text_of(el, tag):
    c = el.find(tag)
    return (c.text or "").strip() if c is not None else ""

def signature(p):
    return (text_of(p, "title"), text_of(p, "sub-title"), text_of(p, "desc"))

def merge_programmes(items):
    items.sort(key=lambda x: (x[0], x[1]))
    out = []
    for start, stop, el in items:
        if out:
            pstart, pstop, pel = out[-1]
            if start == pstart:
                if stop > pstop:
                    out[-1] = (pstart, stop, pel)
                continue
            if signature(el) == signature(pel) and (start - pstop).total_seconds() <= MERGE_GAP_SECONDS:
                out[-1] = (pstart, max(pstop, stop), pel)
                continue
        out.append((start, stop, el))
    return out

def fill_gaps(base, backup):
    """keep every programme in base; add the parts of backup that fall where base has nothing"""
    base = sorted(base, key=lambda x: x[0])
    out = list(base)
    for s, e, el in backup:
        cur = s
        for bs, be, _ in base:
            if be <= cur: continue
            if bs >= e: break
            if bs > cur: out.append((cur, bs, copy.deepcopy(el)))
            cur = max(cur, be)
            if cur >= e: break
        if cur < e: out.append((cur, e, copy.deepcopy(el)))
    return out

def _il_tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Asia/Jerusalem")
    except Exception:
        return dt.timezone(dt.timedelta(hours=2))

SEARCH_SHOW = re.compile(r"great escapes|הבריחות הגדולות|בריחות גדולות", re.I)   # report.txt lists which channel ids carry this show

def find_show(path, label, lo, hi):
    """scan a whole source for SEARCH_SHOW; returns report lines: which channel ids carry the show and when"""
    il = _il_tz()
    names, hits = {}, defaultdict(list)
    ctx = ET.iterparse(path, events=("start", "end"))
    _, root = next(ctx)
    for ev, el in ctx:
        if ev != "end" or el.tag not in ("channel", "programme"):
            continue
        if el.tag == "channel":
            names[el.get("id")] = " / ".join((d.text or "").strip() for d in el.findall("display-name"))[:40]
        else:
            title = text_of(el, "title")
            if SEARCH_SHOW.search(title) or SEARCH_SHOW.search(text_of(el, "desc")[:300]):
                try:
                    st = parse_time(el.get("start"))
                    if lo <= st <= hi: hits[el.get("channel")].append((st, title))
                except Exception:
                    pass
        root.clear()
    out = [f"SEARCH [{label}]: " + (f"{len(hits)} channels carry it" if hits else "not found")]
    for cid, lst in sorted(hits.items(), key=lambda kv: -len(kv[1]))[:12]:
        lst.sort()
        out.append(f"  {cid} | {names.get(cid, '')} | x{len(lst)} | {lst[0][0].astimezone(il):%a %d/%m %H:%M} -> {lst[-1][0].astimezone(il):%a %d/%m %H:%M} | {lst[0][1][:40]}")
    return out

def read_source(path, keep_channel, keep_programme_channel, lo, hi):
    """one pass: returns (channels{id:[names]}, programmes{id:[(s,e,el)]}, total_seen)"""
    channels, progs, seen = {}, defaultdict(list), 0
    ctx = ET.iterparse(path, events=("start", "end"))
    _, root = next(ctx)
    for ev, el in ctx:
        if ev != "end" or el.tag not in ("channel", "programme"):
            continue
        if el.tag == "channel":
            cid = el.get("id")
            names = [(d.text or "").strip() for d in el.findall("display-name")]
            if keep_channel(cid, names):
                channels[cid] = (names, el)
        else:
            seen += 1
            cid = el.get("channel")
            if keep_programme_channel(cid):
                try:
                    s = parse_time(el.get("start")); e = parse_time(el.get("stop") or el.get("start"))
                    if e >= lo and s <= hi:
                        progs[cid].append((s, e, el))
                except Exception:
                    pass
        root.clear()
    return channels, progs, seen

def main(src=PRIMARY, out=OUT, ids_file="channels.txt", now=None, report=REPORT, extras=None, extra_list=EXTRA_LIST):
    extras = EXTRAS if extras is None else extras
    ids = load_ids(ids_file) | set(EXTRA_ONLY) | set(PULTIK)
    _load_tcache()
    now = now or dt.datetime.now(dt.timezone.utc)
    lo = now - dt.timedelta(hours=KEEP_PAST_HOURS); hi = now + dt.timedelta(days=MAX_DAYS_AHEAD)
    path = to_file(src)
    channels, progs, seen = read_source(path, lambda c, n: c in ids, lambda c: c in ids, lo, hi)
    search_lines = []
    try: search_lines += find_show(path, "primary", now - dt.timedelta(hours=12), hi)
    except Exception as e: search_lines.append(f"SEARCH primary failed: {e}")
    merged = {cid: merge_programmes(list(progs.get(cid, []))) for cid in ids}
    names = {cid: (channels[cid][0][0] if cid in channels and channels[cid][0] else NAME_FALLBACK.get(cid, "")) for cid in ids}
    for cid, (nm, _, _) in EXTRA_ONLY.items():
        names[cid] = names[cid] or nm
    for cid, (_, nm) in PULTIK.items():
        names[cid] = names[cid] or nm
    origin = {(cid, m[0]): "primary" for cid in ids for m in merged[cid]}   # for the PEEK section of report.txt
    lines = [f"built: {now:%Y-%m-%d %H:%M} UTC | primary programmes seen: {seen}"]
    # ---- extra sources: extend the days ahead
    _build_alias()
    our_keys = {cid: norm_key(names[cid]) for cid in ids if names[cid]}
    ext_note, listing, extended_ids, extra_keys = [], [], set(), set()
    cleared = set()
    gap_items = defaultdict(list)   # GAP_FILL: [(source label, [(s, e, el)])] per channel
    backup = {}     # EXTRA_ONLY channels: the primary feed, used only to fill gaps the extra source leaves
    for ex in extras:
        try:
            epath = to_file(ex)
            try: search_lines += find_show(epath, ex.rsplit('/', 1)[-1], now - dt.timedelta(hours=12), hi)
            except Exception as e2: search_lines.append(f"SEARCH {ex} failed: {e2}")
            ech, _, _ = read_source(epath, lambda c, n: True, lambda c: False, lo, hi)   # pass 1: channel names only
            by_key = {}
            for ecid, (enames, _) in ech.items():
                listing.append(f"{ecid} | {' / '.join(enames)}")
                for k in {norm_key(n) for n in enames if n} | {norm_key(ecid.split('.')[0])}:
                    if k: by_key.setdefault(k, []).append(ecid); extra_keys.add(k)
            plan = {}   # our id -> candidate extra ids (best guesses first)
            for cid, k in our_keys.items():
                cands = []
                for kk in [k] + ALIAS.get(k, []):
                    cands += [e for e in by_key.get(kk, []) if e not in cands]
                cands = country_filter(names[cid], cands, ech)
                if cands: plan[cid] = cands
            for cid, (_, rx, hint) in EXTRA_ONLY.items():   # Tennis Channel 1: match by name in the chosen source
                if hint in ex:
                    hits = [e for e, (en, _) in ech.items() if any(re.match(rx, n.strip(), re.I) for n in en + [e])]
                    ext_note.append(f"EXTRA_ONLY {cid} <- {ex}: " + (", ".join(hits) if hits else "NO MATCH (look in extra_channels.txt)"))
                    if hits: plan[cid] = hits
            wanted = {e for c in plan.values() for e in c}
            for dcid in DEBUG_MATCH:
                if dcid in plan: ext_note.append(f"MATCH {dcid} {names[dcid][:24]} <- {ex.rsplit('/', 1)[-1]}: {plan[dcid]}")
            gf_wanted = {x for c in GAP_FILL.values() for x in c["extra"] if x in ech}
            wanted |= gf_wanted
            _, eprog, _ = read_source(epath, lambda c, n: False, lambda c: c in wanted, lo, hi)   # pass 2: only matched channels
            for gcid, gcfg in GAP_FILL.items():
                for gx in gcfg["extra"]:
                    if eprog.get(gx):
                        gitems = []
                        for gs, ge, gel in eprog[gx]:
                            if text_of(gel, "title").strip().lower() == "no data": continue
                            gel = copy.deepcopy(gel); gel.set("channel", gcid); gitems.append((gs, ge, gel))
                        gap_items[gcid].append((ex.rsplit("/", 1)[-1] + " " + gx, gitems))
        except Exception as e:
            ext_note.append(f"extra source FAILED: {ex} ({type(e).__name__}: {str(e)[:80]})"); continue
        matched = 0
        for cid, cands in plan.items():
            cands = [e for e in cands if eprog.get(e)]
            if not cands: continue
            if cid in EXTRA_FIRST and cid not in cleared:
                if cid in EXTRA_ONLY: backup[cid] = merged[cid]
                merged[cid] = []; cleared.add(cid)      # drop the primary feed for these channels
            ecid = max(cands, key=lambda e: max(x[1] for x in eprog[e]))   # the candidate that reaches furthest
            if cid in DEBUG_MATCH:
                nod = sum(1 for x in eprog[ecid] if text_of(x[2], "title").strip().lower() == "no data")
                ext_note.append(f"  USED {cid} <- {ecid}: {len(eprog[ecid])} progs ({nod} 'no data'), reaches {max(x[1] for x in eprog[ecid]):%m-%d %H:%M}, primary ends {max((m[1] for m in merged[cid]), default=None)}")
            last = max((m[1] for m in merged[cid]), default=None)
            add = []
            for s, e, el in eprog[ecid]:
                if text_of(el, "title").strip().lower() == "no data": continue   # placeholder programmes of the extra sources
                el = copy.deepcopy(el)
                if last is not None:
                    if e <= last: continue
                    if s < last: s = last
                if e > s:
                    el.set("channel", cid); add.append((s, e, el))
                    origin[(cid, s)] = ex.rsplit("/", 1)[-1] + " " + ecid
            if add:
                merged[cid] = merge_programmes(merged[cid] + add); matched += 1; extended_ids.add(cid)
        ext_note.append(f"extra source ok: {ex} | channels in it: {len(ech)} | my channels extended: {matched}")
    # ---- Pultik: fill the channels that are still empty or short
    need = {c for c in PULTIK if not merged[c] or merged[c][-1][1] < now + dt.timedelta(days=THIN_DAYS)}
    if need:
        try:
            wanted = {PULTIK[c][0] for c in need}
            pprog = read_source(to_file(PULTIK_URL), lambda c, n: False, lambda c: c in wanted, lo, hi)[1]
            got = []
            for cid in sorted(need):
                items = sorted([(a, b, _setch(el, cid)) for a, b, el in pprog.get(PULTIK[cid][0], [])
                                if text_of(el, "title").lower() != "no data"], key=lambda x: x[0])
                before = len(merged[cid])
                if items:
                    merged[cid] = merge_programmes(fill_gaps(merged[cid], items))
                if len(merged[cid]) > before:
                    got.append(cid)
                    ext_note.append(f"PULTIK {cid} {names[cid]}: {len(merged[cid]) - before} programmes added")
            ext_note.append(f"PULTIK done: {len(got)} of {len(need)} channels filled")
            ext_note.append("PULTIK nothing for: " + ", ".join(names[c] for c in sorted(need - set(got))))
        except Exception as e:
            ext_note.append(f"PULTIK FAILED: {type(e).__name__} {str(e)[:80]} (current data kept)")
    for cid, old_items in backup.items():       # Tennis Channel 1: extra source first, primary only where the extra has no programme
        if merged[cid]:
            before = len(merged[cid])
            merged[cid] = merge_programmes(fill_gaps(merged[cid], old_items))
            ext_note.append(f"gap-fill {cid}: {len(merged[cid]) - before} programmes added from the primary source")
    thin = {c for c in ids if not merged[c] or merged[c][-1][1] < now + dt.timedelta(days=THIN_DAYS)}
    if any(n.startswith("extra source FAILED") for n in ext_note) or thin:
        ext_note.append(f"CARRY-OVER trigger: {len(thin)} channels have < {THIN_DAYS} days ahead")
        try:
            prev, psrc = load_previous(ids, lo, hi, out)
            total = 0
            for cid in sorted(ids):
                old_items = prev.get(cid)
                if not old_items: continue
                before = len(merged[cid])
                merged[cid] = merge_programmes(fill_gaps(merged[cid], sorted([(a, b, _setch(el, cid)) for a, b, el in old_items if _carry_ok(cid, el)], key=lambda x: x[0])))
                if len(merged[cid]) > before:
                    total += len(merged[cid]) - before
                    ext_note.append(f"CARRY-OVER {cid}: {len(merged[cid]) - before} programmes from the previous epg.xml.gz")
            ext_note.append(f"CARRY-OVER done: {total} programmes added from {psrc}" if psrc else "CARRY-OVER: no previous epg.xml.gz could be read")
            # the previous file may itself be a broken build (empty channels): walk back through the git history until the empty
            # channels (and the channels that depend on the failed extra sources) are filled, at most 12 downloads, stop after 3 without gain
            need = {c for c in ids if not merged[c]} | set(EXTRA_ONLY) | {c for c in ids if merged[c] and merged[c][-1][1] < now + dt.timedelta(days=THIN_DAYS)}
            if need:
                try:
                    hist, tries, idle = history_sources(), 0, 0
                    for sha, url in hist:
                        if tries >= 24 or idle >= 8: break
                        tries += 1
                        try:
                            hprogs = read_source(to_file(url), lambda c, n: False, lambda c: c in need, lo, hi)[1]
                        except Exception as e:
                            ext_note.append(f"HISTORY {sha}: could not read ({type(e).__name__})"); idle += 1; continue
                        gain = 0
                        for cid in sorted(need):
                            old_items = hprogs.get(cid)
                            if not old_items: continue
                            before = len(merged[cid])
                            merged[cid] = merge_programmes(fill_gaps(merged[cid], sorted([(a, b, _setch(el, cid)) for a, b, el in old_items if _carry_ok(cid, el)], key=lambda x: x[0])))
                            gain += max(0, len(merged[cid]) - before)
                        idle = 0 if gain else idle + 1
                        if gain: ext_note.append(f"HISTORY {sha}: {gain} programmes added")
                except Exception as e:
                    ext_note.append(f"HISTORY FAILED: {type(e).__name__} {str(e)[:80]}")
        except Exception as e:
            ext_note.append(f"CARRY-OVER FAILED: {type(e).__name__} {str(e)[:80]} (current data kept)")
    for cid, gcfg in GAP_FILL.items():
        if cid not in merged: continue
        try:
            tried = []
            for sib in gcfg["same_build"]:
                tried.append((sib, [(a, b, _setch(el, cid)) for a, b, el in merged.get(sib, [])]))
            tried += gap_items.get(cid, [])
            for label, pieces in tried:
                before = len(merged[cid])
                if pieces:
                    merged[cid] = merge_programmes(fill_gaps(merged[cid], sorted(pieces, key=lambda x: x[0])))
                ext_note.append(f"GAP-FILL {cid} <- {label}: {len(merged[cid]) - before} programmes added")
        except Exception as e:
            ext_note.append(f"GAP-FILL {cid} FAILED: {type(e).__name__} {str(e)[:80]} (real data kept)")
    for cid in sorted(LOOP_FILL & set(ids)):
        try:
            merged[cid], n_add = loop_fill(merged[cid], lo, hi)
            ext_note.append(f"LOOP-FILL {cid}: {n_add} programmes added from the daily loop" if n_add else f"LOOP-FILL {cid}: nothing to fill")
        except Exception as e:
            ext_note.append(f"LOOP-FILL {cid} FAILED: {type(e).__name__} {str(e)[:80]} (real data kept)")
    lines += ext_note
    lines.append(f"{'channel':10} {'name':32} {'progs':>5}  coverage")
    kept = after = 0
    with gzip.open(out, "wt", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="my-filtered-epg">\n')
        for cid in sorted(ids, key=lambda s: (len(s), s)):
            if cid in channels:
                f.write(ET.tostring(channels[cid][1], encoding="unicode"))
            elif cid in EXTRA_ONLY:
                f.write(f'<channel id="{cid}"><display-name>{EXTRA_ONLY[cid][0]}</display-name></channel>\n')
            elif cid in PULTIK:
                f.write(f'<channel id="{cid}"><display-name>{names[cid]}</display-name></channel>\n')
        for cid in sorted(ids, key=lambda s: (len(s), s)):
            items = merged[cid]; kept += len(progs.get(cid, [])); after += len(items)
            for s, e, el in items:
                if cid in RETITLE: retitle(el)
                if cid in TRANSLATE: translate_el(el)
                el.set("start", fmt_time(s)); el.set("stop", fmt_time(e)); el.set("channel", cid)
                f.write(ET.tostring(el, encoding="unicode"))
            cov = f"{items[0][0]:%m-%d %H:%M} -> {items[-1][1]:%m-%d %H:%M}" if items else "NO PROGRAMMES"
            lines.append(f"{cid:10} {names[cid][:32]:32} {len(items):5}  {cov}")
        f.write("</tv>\n")
    short = [(cid, merged[cid][-1][1] if merged[cid] else now) for cid in ids if not merged[cid] or merged[cid][-1][1] < now + dt.timedelta(days=WANT_DAYS)]
    lines.append(f"SHORT (< {WANT_DAYS} days ahead): {len(short)} of {len(ids)} channels")
    for cid, end in sorted(short, key=lambda x: x[1]):
        hint = difflib.get_close_matches(our_keys.get(cid, ""), list(extra_keys), n=2, cutoff=0.6) if extra_keys else []
        lines.append(f"  short {cid:8} {names[cid][:30]:30} ends {end:%m-%d %H:%M}" + (f" | similar in extras: {hint}" if hint else ""))
    il = _il_tz()
    lines.append("PEEK: next 24 hours (Israel time) | title [source]")
    for cid in PEEK:
        if cid not in merged: continue
        lines.append(f"  {cid} {names.get(cid, '')}")
        for s, e, el in merged[cid]:
            if e > now and s < now + dt.timedelta(hours=24):
                lines.append(f"    {s.astimezone(il):%a %H:%M} {text_of(el, 'title')[:45]} [{origin.get((cid, s), 'primary/gap')}]")
    lines.append(f"TRANSLATE {sorted(TRANSLATE)}: {_tstats['new']} new, {_tstats['cached']} from cache, {_tstats['failed']} failed (kept in original language)")
    if _tstats["errors"]: lines.append("TRANSLATE errors: " + " | ".join(_tstats["errors"]))
    _save_tcache()
    lines += search_lines
    lines.append(f"total: {kept} kept from primary, {after} after merging/extending")
    open(report, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    if listing:
        open(extra_list, "w", encoding="utf-8").write("\n".join(sorted(listing)) + "\n")
    print("\n".join(lines[:4]), "...", lines[-1], sep="\n")
    if after == 0:
        sys.exit("ERROR: no programmes kept - not publishing an empty EPG")

if __name__ == "__main__":
    main(*(sys.argv[1:2] or []))
