# The Quidditch Cup

Just the Quidditch game from *Back to Hogwarts*, turned into a four-house tournament.

## Run it
    pip install -r requirements.txt
    uvicorn app:app --host 0.0.0.0 --port 8000
Or deploy to Render exactly like the original (render.yaml is included). Set HOST_PIN (default 9110).

## On match day
1. Host opens the site, picks "I'm the host" and enters the PIN. Share this screen on the call.
2. Everyone opens the same link on their own device and picks their name. Guests get sorted into the emptiest house.
3. When both houses have flyers online, the host presses **Start match** on the fixture. Every screen switches to the pitch.
4. 3 minutes. Stick / WASD / arrows to fly, the button or SPACE to catch and throw. Goals are 10. The Snitch shows up with 40 s left, is worth 150 and ends the match.
5. The result goes into the table on its own. From the full-time card, press **Next** for the next game.

## Format
| Day | Games |
|---|---|
| Thu 17 Dec | Matchday 1 (2 games, random draw) |
| Fri 18 Dec | Matchdays 2 and 3 (4 games), which finishes the league |
| Mon 21 Dec | Quarter-final 1 (Qualifier): 1st v 2nd. Quarter-final 2 (Eliminator): 3rd v 4th. Then the Semi-final: loser QF1 v winner QF2 |
| Tue 22 Dec | **Final**: winner QF1 v winner Semi |

League: win 3, draw 1, loss 0. Table ties go to points difference, then points scored, then head-to-head.
Knockouts can't be drawn: a game level at full time goes to golden goal (next score wins).

The dates are only a guide. Matches can be played on any day, in any order, once both teams are known.

## Host tools
* ✎ on a fixture: type in or correct a score (e.g. if a game was played somewhere else), or clear it.
* During a match: **End now** (the score stands) or **Abandon** (nothing is recorded, replay later).
* 🎲 Redraw the league pairings (only before the first match is played).

## Results are kept
Results are saved to `tournament.json` after every change. Render's free plan wipes the disk when it sleeps,
so the host's browser keeps its own copy too. When the host reconnects to an empty server, the browser hands
the results back automatically. **Run the host screen from the same browser every day.**
The free plan also takes about a minute to wake up the first time someone opens it each day.
