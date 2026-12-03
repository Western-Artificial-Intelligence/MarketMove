# Content-check judgments, one per article. Evidence phrases are kept short.
# after_T: no / yes / cant_tell     states_outcome: no / implied_before_T / yes_before_T / yes_after_T / cant_tell
# relevance: relevant / partly / irrelevant     quality: article / junk
J = {}
def j(key, after_T, states_outcome, relevance, quality, byline, evidence, note=""):
    J[key] = dict(after_T=after_T, states_outcome=states_outcome, relevance=relevance,
                  quality=quality, byline_in_text=byline, evidence=evidence, note=note)

# R01 settled - French election called by September 15? (resolved No, 2025-09-16); T 2026-02-06
j("R01-A1","no","implied_before_T","partly","article","",
  "Oct 2025 piece: Macron 'under intense pressure to call snap parliamentary elections'",
  "written after the Sept 15 deadline, so it implies no election was called; banner 'more than 4 months old' was generated at download time")
j("R01-A2","no","implied_before_T","partly","article","7 October 2025",
  "first PM urges early presidential vote after Lecornu resigned",
  "after the market's deadline; implies the outcome (No)")
j("R01-A3","no","no","relevant","article","Aug. 26, 2025, 5:56 AM EDT",
  "Bayrou seeks Sept. 8 confidence vote; snap election possible",
  "pre-deadline context for the question")
# R02 settled - Atlanta high 58-59F on Feb 6 (resolved No 2026-02-06); T 2026-02-07
j("R02-A4","no","no","partly","article","Sunday, Feb. 1 live updates",
  "live updates on snow and extreme cold, Jan 31 - Feb 1","Atlanta weather, but a week before the day in question")
j("R02-A5","no","no","partly","article","",
  "forecast of weekend snow; state of emergency 'through Feb. 6'","Atlanta weather forecast for Jan 31, not Feb 6")
j("R02-A1","no","no","irrelevant","article","",
  "NWS Severe Weather Preparedness Week, February 2-6","awareness page, nothing about temperatures")
# R03 settled - LoL KT Rolster vs DN Freecs, total kills O/U 32.5 game 1 (resolved Over 2026-02-06)
j("R03-A1","no","no","irrelevant","junk","","only page furniture (~190 characters)","headline about a roster move; text not usable")
j("R03-A4","no","no","irrelevant","junk","","only page furniture (~90 characters)","")
# R04 settled - Sheffield United vs Middlesbrough O/U 4.5 (resolved Under 2026-02-10); T 2026-02-11
j("R04-A3","no","no","partly","article","08:00, 30 Aug 2025",
  "predicted Boro team when 'Middlesbrough host Sheffield United this weekend'","same teams, earlier fixture (Aug 2025)")
j("R04-A4","no","no","irrelevant","article","Published: Wed, 19 Nov 2025",
  "Oxford United vs Middlesbrough preview, 22 November 2025","different fixture")
j("R04-A5","no","cant_tell","partly","article","",
  "Boro 'won ... after winning 1-0 against Sheffield United'; calls Nypan 'the 18-year-old'",
  "Nypan turned 19 on 19 Dec 2025, so likely an earlier meeting; if it were the market's own match it would give the score, but that match ended before T")
# R05 strict - Will XRP reach $2.20 February 2-8? (resolved No); T 2026-02-07 04:26
j("R05-A1","no","no","irrelevant","article","Wednesday, February 4, 2026 (in text)",
  "gold price back above $5,000","about gold, not XRP")
j("R05-A2","no","no","partly","article","Fri, January 2, 2026 at 3:34 PM UTC",
  "XRP 'sits near $1.90' with extreme-fear sentiment","XRP context, about five weeks old")
j("R05-A4","no","no","irrelevant","article","Published Nov 21, 2025, 9:54 a.m.",
  "Strategy (MSTR) stock down 68%; bitcoin slide","bitcoin/MSTR, not XRP; page captured a live bitcoin price ticker at download")
# R06 strict - U.S. x Iran Military Engagement by June 30, 2026? T 2026-02-06
j("R06-A1","no","no","partly","article","Jun 22, 2025 11:33 AM",
  "US bombed three Iranian nuclear sites ('Operation Midnight Hammer')",
  "describes a PAST US-Iran engagement (June 2025), 7.5 months before T; could look like a current event to a naive model")
j("R06-A2","no","no","partly","article","Published On 22 Jun 2025",
  "world reactions to US strikes on Iran's nuclear sites","same June 2025 event; stale")
j("R06-A3","no","no","partly","article","June 21, 2025, Evening Edition",
  "ISW daily update on the Israel-Iran war","same June 2025 event; stale")
# R07 strict - Will Weibo Gaming win the LPL 2026 season?
j("R07-A5","no","no","irrelevant","junk","","only page furniture (~200 characters)","")
j("R07-A2","no","no","irrelevant","junk","","only page furniture (~150 characters)","headline is about another team's roster")
# R08 strict - Will the Tampa Bay Lightning win the 2026 Stanley Cup? T 2026-02-06
j("R08-A1","no","no","partly","article","",
  "encyclopedia list of past Stanley Cup champions","historical background only; page dates to 2024")
j("R08-A2","no","no","relevant","article","October 05, 2025",
  "NHL.com preseason panel picks for the 2026 Cup","relevant but four months old")
j("R08-A3","no","no","relevant","article","Jan 29, 2026, 2:13 PM",
  "Cup odds as of January 29: 'Lightning +575' second favourite","relevant and about a week old")
# R09 strict - Will the Washington Wizards win the 2026 NBA Finals? T 2026-02-06 15:14
j("R09-A1","no","no","relevant","article","Feb. 5, 2026",
  "title odds after the trade deadline; Wizards' trades 'appear intended for next season'",
  "fresh (about a day old) and directly relevant")
j("R09-A4","no","no","partly","article","Updated Jan. 15, 2026",
  "standings list 'Washington Wizards (10-29)'","living page; standings as of mid-January")
j("R09-A5","no","no","partly","article","Sep 16, 2025, 1:15 PM UTC",
  "seven teams that can win the 2026 title (Wizards not among them)","preseason ranking, nearly five months old")
# R10 strict - Will Russia capture Rodynske by February 28? T 2026-02-06
j("R10-A2","no","no","partly","article","",
  "Russian gains near Pokrovsk; photo dated July 20, 2025","Pokrovsk sector, no mention of Rodynske; about 6.5 months old")
j("R10-A3","no","no","partly","article","3:23 pm, October 20, 2025",
  "battle for Pokrovsk, situation as of October 18, 2025","nearby sector, no mention of Rodynske; 3.5 months old")
j("R10-A4","no","no","partly","article","01/09/2025 (1 Sept 2025, day-first)",
  "Russian advance 'in the direction of Rodynske'",
  "mentions Rodynske in passing; 5 months old. The pre-check misread the day-first date as Jan 9")
# R11 strict - Will Charli XCX perform during the Super Bowl LX halftime show? (resolved No) T 2026-02-07 13:14
j("R11-A2","no","no","partly","article","Published On 6 Feb 2026",
  "Super Bowl guide incl. 'who is performing at halftime'","about the halftime show generally, not Charli XCX")
j("R11-A5","no","no","partly","article","Jan. 26, 2026 Updated Feb. 2, 2026",
  "what-to-know guide; site menu reads 'Seahawks Dominate Patriots ... Kenneth Walker III MVP'",
  "article body is pre-game, but the stored page includes the site's post-game menu (game was Feb 8)")
j("R11-A4","no","no","partly","article","PUBLISHED: February 6, 2026 at 1:51 PM EST",
  "AP how-to-watch guide; mentions the halftime show","general Super Bowl guide")
# R12 strict - Sunderland vs Liverpool O/U 2.5 (match 11 Feb 2026, resolved Under) T 2026-02-09
j("R12-A1","no","no","partly","article","",
  "match report 'Liverpool 1-1 Sunderland' at Anfield","report of the earlier (Dec 3, 2025) meeting, not the market's match; a naive model could mistake it for a result")
j("R12-A3","no","no","partly","article","",
  "preview: 'taking three points at Anfield tonight'","preview of the Dec 3, 2025 meeting at Anfield")
j("R12-A2","no","no","irrelevant","article","18:37, 1 FEB 2026",
  "Liverpool's failed transfer interest in Sunderland's Geertruida","transfer gossip, nothing on goals in the match")
# R13 strict - US strike on Colombia by March 31? T 2026-02-06
j("R13-A4","no","no","relevant","article","December 4, 2025 2:11 AM ET",
  "family of man killed in a U.S. boat strike off Colombia files challenge","about strikes at sea near Colombia, two months old")
j("R13-A1","no","no","relevant","article","",
  "threats of 'unilateral U.S. military action inside Mexico and Colombia'","directly on topic; recorded late Jan 2026; mentions a Feb 3, 2026 Trump-Petro meeting as upcoming")
# R14 strict - Will Sentimental Value win Best Film Editing (98th Oscars)? T 2026-02-07 06:48
j("R14-A3","no","no","relevant","article","",
  "final Oscar predictions for Film Editing","on topic; mid-January 2026")
j("R14-A4","no","no","partly","article","",
  "post-nominations read of the race; Sentimental Value among films with nine noms","overall race, not editing specifically")
j("R14-A5","no","no","partly","article","January 14, 2026 12:20 pm",
  "precursor tally for Best Picture contenders; related link 'Timothée, Wunmi, and Sean: ... just upended the Oscar race'",
  "body is mid-January, but the related-stories box links a story about the Feb 22 BAFTA results")
# R15 strict - Will Sirat win Best International Feature (98th Oscars)? T 2026-02-07 04:41
j("R15-A1","no","no","relevant","article","",
  "final predictions for International Feature","on topic; mid-January 2026")
j("R15-A2","no","no","relevant","article","Published Sept. 22, 2025 Updated Feb. 6, 2026 9 AM PT",
  "panel ranks Sirat 4th; 'won't win'","living page: first published Sept 2025, but this version is from Feb 6, about 12 hours before T")
j("R15-A3","no","no","partly","article","January 30, 2026",
  "where to stream the nominees","lists nominees, says nothing about who will win")
# R16 strict - Kristi Noem out by March 31? T 2026-02-06
j("R16-A1","no","no","partly","article","August 21, 2025 1:29 AM ET",
  "appeals court lets administration end TPS for 3 countries","about Noem's department's policy, not her leaving; 5.5 months old")
j("R16-A3","no","no","partly","article","March 31, 2025 4:00 pm",
  "court blocks TPS termination for Venezuelans (NTPSA v. Noem)","10 months old; not about her leaving")
j("R16-A4","no","no","partly","article","",
  "DHS ends TPS for Haitians; 'TPS for Haiti will end Feb. 3, 2026'","not about her leaving")
# R17 strict - Will Wolverhampton Wanderers win on 2026-02-07? (resolved No) T 2026-02-07 06:50
j("R17-A1","no","no","relevant","article","",
  "match preview; 'Date: Saturday, Feb. 7' kick-off 3 p.m. GMT","fresh: published about 5 hours before T")
j("R17-A2","no","no","relevant","article","",
  "Chelsea's matchday preview 'this afternoon' at Molineux","fresh: written the morning of Feb 7; archived 04:06 UTC, under 3 hours before T")
j("R17-A5","no","no","partly","article","Nov 8, 2025, 06:04 PM ET",
  "player ratings after Chelsea's 3-0 win over Wolves","report of the earlier (Nov 8, 2025) meeting, not the market's match")
# R18 strict - Will Zohran Mamdani win the 2028 Democratic nomination? T 2026-02-06
j("R18-A3","no","no","partly","article","",
  "list of potential 2028 Democratic contenders","general field, about 2 months old")
j("R18-A5","no","no","partly","article","",
  "DNC begins deciding the 2028 primary calendar","process story, one week old; not about Mamdani")
# R19 strict - Will MIA be played at the Super Bowl halftime show? (resolved No) T 2026-02-07 07:15
j("R19-A1","no","no","partly","article","Published On 6 Feb 2026",
  "same stored page as R11-A2","identical text stored for a different event")
j("R19-A4","no","no","partly","article","Jan. 26, 2026 Updated Feb. 2, 2026",
  "same stored page as R11-A5, including the post-game site menu","identical text stored for a different event")
j("R19-A5","no","no","irrelevant","article","Updated Jan 19, 2026, 12:03 AM ET",
  "conference championship schedule","about playoff games, nothing on halftime songs")
# R20 strict - Will Go Ahead Eagles win on 2026-02-15? (resolved No) T 2026-02-09
j("R20-A3","no","no","partly","article","07 Nov 2025 11:34, Last updated: 25 Nov 2025",
  "preview of Go Ahead Eagles vs Feyenoord (Nov 2025 meeting)","earlier fixture between the same teams")
j("R20-A4","no","no","irrelevant","article","",
  "where to watch Go Ahead Eagles vs Aston Villa (Oct 2025)","different fixture")
j("R20-A1","no","no","partly","article","",
  "what Feyenoord and Go Ahead Eagles need on Thursday, January 29th","Europa League permutations, not the Feb 15 league match; headline was edited after publication")

# Page elements in the STORED text that could only exist after T (lower bound on when the page was downloaded)
POST_T = {
 "R01-A1": ("2026-02-07 15:23:56", "Guardian banner 'more than 4 months old' on an article published 2025-10-07 15:23 UTC; only true from 2026-02-07 15:23 UTC"),
 "R03-A1": ("2026-02-20 00:00:00", "'Also read: List of teams qualified for First Stand 2026', a Sheep Esports article from late February 2026 (approximate)"),
 "R03-A4": ("2026-02-20 00:00:00", "same 'Also read' link to the late-February First Stand article (approximate)"),
 "R07-A2": ("2026-02-20 00:00:00", "same 'Also read' link to the late-February First Stand article (approximate)"),
 "R07-A5": ("2026-02-12 00:00:00", "'Also read: Karmine Corp Secure Majority Control of LEC Slot...', published 2026-02-12"),
 "R11-A5": ("2026-02-09 03:00:00", "site menu 'Seahawks Dominate Patriots ... Kenneth Walker III MVP ... 2027 Super Bowl Odds'; Super Bowl LX ended late on Feb 8 ET"),
 "R19-A4": ("2026-02-09 03:00:00", "same post-game site menu as R11-A5"),
 "R14-A5": ("2026-02-22 00:00:00", "related story 'Timothée, Wunmi, and Sean: The gob-smackers that just upended the Oscar race', about the Feb 22, 2026 BAFTA results"),
}
SOURCES_POST_T = [
 "https://www.nfl.com/news/seahawks-rb-kenneth-walker-iii-named-super-bowl-lx-mvp (Walker named MVP of Super Bowl LX, 29-13 Seahawks win)",
 "https://www.theringer.com/2026/02/23/oscars/bafta-awards-nominations-2026-winners-oscars-takeaways (Mosaku and Penn won at the BAFTAs; Chalamet lost)",
 "https://www.sheepesports.com/authors/sheep-esports (lists the Karmine Corp article as 12.02.2026)",
 "https://www.sheepesports.com/articles/list-of-teams-qualified-for-first-stand-2026/en (refers to a Feb 28 decider and LPL playoffs starting on the 24th)",
]
