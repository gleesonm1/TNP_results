# cd /Users/gleesonm/projects/TNP
# source zwift-env/bin/activate

# import 
from zpdatafetch import Result, Sprints, ZP
import json
import pandas as pd
import numpy as np
import asyncio
import time
import argparse
import os
import pickle

parser = argparse.ArgumentParser(description="Process Zwift Stage Race Data")
parser.add_argument(
    "--mode",
    choices=["all", "add"],
    default="all",
    help="'all' rebuilds everything from scratch; 'add' fetches only new/unprocessed races.",
)
parser.add_argument(
    "--races",
    nargs="+",
    type=int,
    help="Space-separated list of race IDs to fetch (e.g. --races 5604936 5604938)",
)

args = parser.parse_args()

# Log in to Zwiftpower once and share the session with every fetch;
# logging in separately for each race gets rejected (403) after a few races
zp_session = ZP()
zp_session.login()

# set up information
# TNP Festive 500: 8 stages (24-31 Dec 2026), 62.5 km each, six time slots per stage listed in start order
# (06:20, 12:20, 17:25, 19:25 GMT, then 00:35 and 03:35 GMT the following day). Race IDs = Zwift event IDs.
round = {'Round 1': [5827786,5827788,5827789,5827790,5827791,5827792],   # Watopia - Tick Tock
         'Round 2': [5827793,5827794,5827796,5827797,5827798,5827799],   # Makuri Islands - Sleepless City
         'Round 3': [5827800,5827803,5827805,5827806,5827809,5827810],   # London - Greater London Flat
         'Round 4': [5827811,5827813,5827814,5827815,5827817,5827818],   # New York - The 6 Train
         'Round 5': [5827820,5827821,5827822,5827823,5827824,5827825],   # France - R.G.V.
         'Round 6': [5828052,5828058,5828059,5828060,5828061,5828062],   # Innsbruck - Innsbruckring
         'Round 7': [5827830,5827831,5827832,5827833,5827834,5827835],   # Richmond - The Fan Flats
         'Round 8': [5827837,5827838,5827839,5827840,5827841,5827842]}   # Scotland - Loch Loop

# all stages are mass-start scratch races
race_type = {key: "scratch" for key in round}

# every stage is the same length, so distance raced = stages completed x stage distance
STAGE_DISTANCE_KM = 62.5

# results added by hand (e.g. a ride missing from ZwiftPower). They are added on every run after the
# ZwiftPower data is loaded, and replace any ZwiftPower result for that rider in that round. time in seconds.
# e.g. {'round': 'Round 3', 'race_id': 5827800, 'pen': 'A', 'category': 'A', 'zwift_id': 123456,
#       'name': 'Rider Name', 'team_name': 'Team', 'age': 'Mas', 'time': 1*3600 + 32*60 + 10},
manual_results = [
]

pen_order = ['A', 'B', 'C', 'D', 'E']
pen_rank = {p: i for i, p in enumerate(pen_order)}

#### LIST OF SPRINT SEGMENTS ####
sprint_list = {
    "Champion's Sprint": (
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
),
    "Fuego Flats Short": (
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
),
    "Champs-Élysées Sprint": (
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
),
    'Breakaway Brae Reverse': (
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
),
    'Breakaway Brae': (
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
)
}
#### LIST OF KQOM SEGMENTS ####
KQOM_list = {
    'Sgurr Summit South': (
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
),
    'Sgurr Summit North': (
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
),
    'Montmartre KOM': (
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
),
    "NY Climb Forward": (
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
),
    "NY Climb Reverse": (
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
),
    "Titans Grove Reverse":(
    [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]
),
    
}


# define how to determine rank of rider if present in multiple rounds
def choose_pen(df):
    eligible = df[df['count'] >= len(round) - 1]
    if not eligible.empty:
        return (
            eligible
            .sort_values(
                by=['count', 'pen'],
                ascending=[False, True],
                key=lambda s: s.map(pen_rank) if s.name == 'pen' else s
            )
            .iloc[0]['pen']
        )

    return (
        df
        .sort_values(by='pen', key=lambda s: s.map(pen_rank))
        .iloc[0]['pen']
    )

def add_manual_results(out, e_gap_raw):
    """Adds the manual_results rows to the round results, replacing any ZwiftPower result for that rider in that round."""
    for entry in manual_results:
        key = entry['round']
        time_col = 'time' + key.split()[-1]
        row = pd.DataFrame([{**{c: v for c, v in entry.items() if c not in ('round', 'time')}, time_col: float(entry['time'])}])
        for d in (out, e_gap_raw):
            df = d.get(key, pd.DataFrame())
            if not df.empty:
                df = df[df['zwift_id'] != entry['zwift_id']]
            d[key] = pd.concat([df, row], ignore_index=True).sort_values(by=['pen', time_col], ignore_index=True)
    return out, e_gap_raw

def assign_points(df, segment, points_scale):
    points_col = segment + " points"

    df[points_col] = 0  # default

    for pen, g in df.groupby('pen'):
        valid = g[g[segment].notna()].copy()

        if valid.empty:
            continue

        valid = valid.sort_values(segment)
        valid['rank'] = range(1, len(valid) + 1)

        valid[points_col] = valid['rank'].apply(
            lambda r: points_scale[r - 1] if r <= len(points_scale) else 0
        )

        df.loc[valid.index, points_col] = valid[points_col]

    return df

# Function to convert seconds to hh:mm:ss
def format_seconds(total_seconds):
    hours = int(total_seconds // 3600)
    minutes = int((total_seconds % 3600) // 60)
    seconds = int(total_seconds % 60)
    dec = int(np.round(1000*(total_seconds % 1)))
    if np.nanmax(hours) > 0:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{dec:03d}"
    elif np.nanmax(minutes) > 0:
        return f"{minutes:02d}:{seconds:02d}.{dec:03d}"
    else:
        return f"{seconds:02d}.{dec:03d}"

async def fetch_race_data(race_id):
    result = Result()
    result.set_zp_session(zp_session)

    print(f"Fetching results of race {race_id}")
    race_data = await result.afetch(race_id)

    data_dict = json.loads(result.json())
    raw_data = data_dict[f"{race_id}"]['data']

    df = pd.DataFrame(raw_data)

    return df 

async def fetch_prime_data(race_id):
    prime = Sprints()
    prime.set_zp_session(zp_session)
    print(f"Getting KQOM and Sprint data for race {race_id}")
    prime_data = await prime.afetch(race_id)

    data_dict = json.loads(prime.json())

    return data_dict[str(race_id)]['data']

# Zwiftpower rate limits requests (429). Each Sprints fetch also fires ~10 primes requests at once,
# so pause between races and back off when rate limited.
REQUEST_DELAY = 3                     # seconds before every fetch
RATE_LIMIT_WAITS = [30, 60, 120, 240] # seconds to wait before each retry after a 429

def is_rate_limited(e):
    """True if a 429 appears anywhere in the exception, its causes or (for task groups) its sub-exceptions."""
    if e is None:
        return False
    if '429' in str(e):
        return True
    if any(is_rate_limited(sub) for sub in getattr(e, 'exceptions', [])):
        return True
    return is_rate_limited(e.__cause__)

def run_fetch(fetch, race_id):
    """Runs fetch_race_data / fetch_prime_data for one race with a delay and 429 retries."""
    for wait in RATE_LIMIT_WAITS + [None]:
        time.sleep(REQUEST_DELAY)
        try:
            return asyncio.run(fetch(race_id))
        except Exception as e:
            if wait is None or not is_rate_limited(e):
                raise
            print(f"Rate limited by Zwiftpower on race {race_id}, waiting {wait}s before retrying")
            time.sleep(wait)


if args.mode == "all":
    #### INDIVIDUAL GC ####
    out = {}
    e_gap_raw = {}

    gc_cols = ['pen', 'category', 'zwift_id', 'name', 'team_name', 'age']
    columns = ['pen', 'category', 'zwift_id', 'name', 'team_name', 'age', 'time']

    ## Scrape raw result data for the columns listed above.
    dfs = []
    for idx, key in enumerate(round):
        dfs = [] 
        race_id = round[key]
        res = pd.DataFrame()
        res_e_gap = pd.DataFrame()
        if len(race_id) > 0:
            for i in race_id:
                df = run_fetch(fetch_race_data, i)
                
                if len(df)>0:
                    df = df[columns]
                    df['race_id'] = np.zeros(len(df)) + i

                    
                    dfs.append(df)

            if len(dfs)>0:
                res = pd.concat(dfs, ignore_index=True)
                res_e_gap = res.copy()

                # if duplicates only take lowest time
                res = res.loc[res.groupby('zwift_id')['time'].idxmin()].reset_index(drop=True)

                res.sort_values(by = ['pen', 'time'], ignore_index=True, inplace = True)
                res_e_gap.sort_values(by = ['pen','time'], ignore_index=True, inplace=True)

                res = res.rename(columns={'time': 'time'+str(idx+1)})
                res_e_gap = res_e_gap.rename(columns = {'time':'time'+str(idx+1)})
                
                gc_cols.append('time'+str(idx+1))

        out[key] = res
        e_gap_raw[key] = res_e_gap

    with open('gc_raw.pkl', 'wb') as f:
        pickle.dump(out, f)

    with open('egap_raw.pkl', 'wb') as f:
        pickle.dump(e_gap_raw, f)

    # manual results are added after saving, so the pickles only hold ZwiftPower data
    out, e_gap_raw = add_manual_results(out, e_gap_raw)

    all_rounds = [
        df[df.columns.intersection(gc_cols)] # Only take columns that exist in THIS df
        for key, df in out.items()
        if key != 'GC' and not df.empty
    ]

    all_gc_rows = pd.concat(all_rounds, ignore_index=True)
    time_cols = [c for c in all_gc_rows.columns if c.startswith('time')]
    assert all_gc_rows.groupby('zwift_id')[time_cols].count().max().max() <= 1

    pen_counts = (
        all_gc_rows
        .groupby(['zwift_id', 'pen'])
        .size()
        .reset_index(name='count')
    )

    gc_pen = (
        pen_counts
        .groupby('zwift_id')
        .apply(choose_pen, include_groups = False)
        .reset_index(name='pen')
    )

    gc_base = (
        all_gc_rows
        .groupby('zwift_id', as_index=False)
        .agg({
            'category': 'first',
            'name': 'first',
            'team_name': 'first',
            'age': 'first',
            **{c: 'min' for c in time_cols}   # keep round times
        })
    )

    gc = (
        gc_base
        .merge(gc_pen, on='zwift_id', how='left')
        .sort_values(by='pen', key=lambda s: s.map(pen_rank), ignore_index=True)
    )

    gc['races'] = gc[time_cols].count(axis=1)
    gc['distance raced'] = gc['races'] * STAGE_DISTANCE_KM

    # calculate offsets
    gc['total_time'] = gc[time_cols].sum(axis=1)

    gc['time_offset'] = np.zeros(len(gc))
    gc.loc[gc['races'] == gc['races'].max(),'time_offset'] = gc['total_time'] - gc.loc[gc['races'] == gc['races'].max()].groupby('pen')['total_time'].transform('min')
    gc.loc[gc['races'] < gc['races'].max(), 'time_offset'] = np.nan

    gc.sort_values(by = ['pen', 'races', 'total_time'], ascending = [True, False, True], 
                ignore_index=True, inplace = True)

    out['GC'] = gc[['zwift_id', 'pen', 'category', 'age', 'name', 'team_name', 'total_time', 'time_offset', 'races', 'distance raced']]

    #### eGAP ####
    e_gap = {}

    max_race_ids = out['GC'].loc[out['GC']["races"] == out['GC']["races"].max(), "zwift_id"]

    for key, df in e_gap_raw.items():
        if df.empty:
            continue
            
        df_filtered = df[df["zwift_id"].isin(max_race_ids)].copy()
        
        if key != "GC":
            # Determine the round number dynamically (e.g., "Round 1" -> "1" -> "time1")
            round_num = key.split()[-1]
            time_col = f"time{round_num}"
            
            rtype = race_type.get(key, "scratch")
            
            if rtype == "TT":
                # Group by 'pen' and subtract the min round time within that pen
                min_times = df_filtered.groupby('pen')[time_col].transform('min')
                df_filtered['e_gap'] = df_filtered[time_col] - min_times
                
            elif rtype == "scratch":
                # Group by both 'pen' and 'race_id' and subtract the winning race time
                min_times = df_filtered.groupby(['pen', 'race_id'])[time_col].transform('min')
                df_filtered['e_gap'] = df_filtered[time_col] - min_times

            df_filtered = df_filtered.loc[df_filtered.groupby('zwift_id')['e_gap'].idxmin()].reset_index(drop=True)

            e_gap[key] = df_filtered
        # else:
            
    egap_gc = out['GC'].copy()
    egap_gc_filtered = egap_gc[egap_gc["zwift_id"].isin(max_race_ids)].copy()
    e_gap['GC'] = egap_gc_filtered

    egap_totals = (
        pd.concat([
            df[['zwift_id', 'e_gap']] 
            for k, df in e_gap.items() 
            if k != 'GC' and 'e_gap' in df.columns
        ])
        .groupby('zwift_id', as_index=False)['e_gap']
        .sum()
    )

    # Merge the accumulated total into the GC DataFrame
    e_gap['GC'] = e_gap['GC'].merge(egap_totals, on='zwift_id', how='left')

    e_gap['GC'] = e_gap['GC'][['zwift_id', 'pen', 'category', 'age', 'name', 'team_name', 'e_gap', 'total_time']]

    #### TEAM GC ######
    teams = gc['team_name'].unique()

    team_gc = {}
    team_gc_cols = ['pen','team_name']

    for idx, key in enumerate(round):
        rows = []
        if key != "GC" and not out[key].empty:
            df = out[key]
            time_col = f"time{idx+1}"

            for (pen, team), g in df.groupby(['pen', 'team_name']):
                if len(g) >= 3:
                    if len(team)>0:
                        team_time = g[time_col].nsmallest(3).sum()
                        rows.append({
                            'round': key,
                            'pen': pen,
                            'team_name': team,
                            f'time{idx+1}': team_time,
                            f'racers{idx+1}': 3,
                        })
                else:
                    if len(team)>0:
                        team_time = g[time_col].sum()
                        rows.append({
                            'round': key,
                            'pen': pen,
                            'team_name': team,
                            f'time{idx+1}': team_time,
                            f'racers{idx+1}': len(g),
                        })

            team_gc_cols.append(f"time{idx+1}")
            team_gc_cols.append(f"racers{idx+1}")

        team_gc[key] = pd.DataFrame(rows)

    all_rounds = [
        df[df.columns.intersection(team_gc_cols)] # Only take columns that exist in THIS df
        for key, df in team_gc.items()
        if key != 'GC' and not df.empty
    ]

    if len(all_rounds) > 0:
        all_team_rows = pd.concat(all_rounds, ignore_index=True)
        time_cols = [c for c in all_team_rows.columns if c.startswith('time')]
        racer_cols = [c for c in all_team_rows.columns if c.startswith('racers')]
        # assert all_team_rows.groupby('team_name')[time_cols].count().max().max() <= 1

        pen_counts = (
            all_team_rows
            .groupby(['pen', 'team_name'])
            .size()
            .reset_index(name='count')
        )

        gc_team = (
            all_team_rows
            .groupby(['team_name', 'pen'], as_index=False)
            .agg({
                **{c: 'min' for c in time_cols},     # Keep round times (minimum time)
                **{c: 'first' for c in racer_cols}  # Copy across racer data
            })
        )

        gc_team['racers'] = gc_team[racer_cols].sum(axis=1)
        gc_team['total_time'] = gc_team[time_cols].sum(axis=1)

        gc_team['time_offset'] = np.zeros(len(gc_team))
        gc_team.loc[gc_team['racers'] == gc_team['racers'].max(),'time_offset'] = gc_team['total_time'] - gc_team.loc[gc_team['racers'] == gc_team['racers'].max()].groupby('pen')['total_time'].transform('min')
        gc_team.loc[gc_team['racers'] < gc_team['racers'].max(), 'time_offset'] = np.nan

        gc_team.sort_values(by=['pen', 'racers', 'total_time'], ascending=[True, False, True], 
                    ignore_index=True, inplace=True)

        # 1. Interleave time_cols and racer_cols (e.g., time1, racers1, time2, racers2)
        alternating_cols = [col for pair in zip(time_cols, racer_cols) for col in pair]
        
        # 2. Define your base columns
        base_cols = ['pen', 'team_name', 'total_time', 'time_offset', 'racers']
        
        # 3. Combine them to slice the DataFrame
        team_gc['GC'] = gc_team[base_cols + alternating_cols]
    else:
        team_gc['GC'] = pd.DataFrame()

    # #### ISOLATE THE SPRINT AND KOMS FOUND IN THE RACES ####
    sprint = gc[["zwift_id", "pen", "category", "name", "team_name", "races"]].copy()
    KQOM = gc[["zwift_id", "pen", "category", "name", "team_name", "races"]].copy()

    names = []
    race_sprint = {} 
    for idx, key in enumerate(round):
        if race_type[key] != "TT":
            race_id = round[key]
            if len(race_id) > 0:
                for i in race_id: 
                    race_sprint[i] = run_fetch(fetch_prime_data, i)

                    if len(race_sprint[i])>0.0:
                        for k in range(len(race_sprint[i][0]['sprints'])):
                            name = race_sprint[i][0]['sprints'][k]['name']
                            if name not in names:
                                names.append(name)

    with open('prime_raw.pkl', 'wb') as f:
        pickle.dump([names, race_sprint], f)

    sprints = [x for x in names if x in sprint_list or 'Sprint' in x]
    kqoms = [x for x in names if x in KQOM_list or 'KOM' in x]
    for x in names:
        if "Sprint" in x:
            sprint_list.update({x: [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]})
        if "KOM" in x:
            KQOM_list.update({x: [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]})
    sprint[sprints] = 0.0
    KQOM[kqoms] = 0.0

    sprint = sprint.loc[sprint['races'] == np.nanmax(sprint['races'])].reset_index(drop = True)
    KQOM = KQOM.loc[(KQOM['races'] == np.nanmax(KQOM['races']))].reset_index(drop = True)

    race_round = {r: key for key, ids in round.items() for r in ids}

    for race_key, race in race_sprint.items():
        key = race_round.get(race_key)
        if key is None or out[key].empty:
            continue
        # race each rider's fastest finish came from in this round (out keeps only that ride)
        fastest_race = out[key].set_index('zwift_id')['race_id']

        for i in range(len(race)):
            rider = race[i]['zwift_id']
            # only use segment times from the race of the rider's fastest finish
            if fastest_race.get(rider) != race_key:
                continue

            for k in race[i]['sprints']:
                if k['name'] in sprint.columns:
                    if len(sprint.loc[sprint['zwift_id'] == rider, k['name']]) > 0.0:
                        if sprint.loc[sprint['zwift_id'] == rider, k['name']].values[0] == 0.0:
                            sprint.loc[sprint['zwift_id'] == rider, k['name']] = k['msec']
                        else:
                            sprint.loc[sprint['zwift_id'] == rider, k['name']] = np.nanmin([sprint.loc[sprint['zwift_id'] == rider, k['name']].values[0],k['msec']])      
                if k['name'] in KQOM.columns:
                    if len(KQOM.loc[KQOM['zwift_id'] == rider, k['name']]) > 0.0:
                        if KQOM.loc[KQOM['zwift_id'] == rider, k['name']].values[0] == 0.0:
                            KQOM.loc[KQOM['zwift_id'] == rider, k['name']] = k['msec']
                        else:
                            KQOM.loc[KQOM['zwift_id'] == rider, k['name']] = np.nanmin([KQOM.loc[KQOM['zwift_id'] == rider, k['name']].values[0],k['msec']])

    sprint = sprint.replace(0.0, np.nan)
    KQOM = KQOM.replace(0.0, np.nan)

    #### Create final sprint and KQOM tables for export ####
    for s in sprint_list.keys():
        if s in sprint:
            sprint = assign_points(sprint, s, sprint_list[s])

    if "Total Points" in sprint.columns:
        sprint = sprint.drop(columns="Total Points")

    sprint['Total Points'] = sprint.loc[:,sprint.columns.str.contains("points")].sum(axis = 1)
    sprint = sprint[list(sprint.columns[:5]) + ["Total Points"] + list(sprint.columns[5:-1])]
    sprint = sprint.sort_values(['pen', 'Total Points'], ascending = [True,False])

    for k in KQOM_list.keys():
        if k in KQOM:
            KQOM = assign_points(KQOM, k, KQOM_list[k])

    if "Total Points" in KQOM.columns:
        KQOM = KQOM.drop(columns="Total Points")

    KQOM['Total Points'] = KQOM.loc[:,KQOM.columns.str.contains("points")].sum(axis = 1)
    KQOM = KQOM[list(KQOM.columns[:5]) + ["Total Points"] + list(KQOM.columns[5:-1])]
    KQOM = KQOM.sort_values(['pen', 'Total Points'], ascending = [True,False])

elif args.mode == "add":
    race_id = args.races

    ###### Individual GC ######

    gc_cols = ['pen', 'category', 'zwift_id', 'name', 'team_name', 'age']
    columns = ['pen', 'category', 'zwift_id', 'name', 'team_name', 'age', 'time']

    with open('gc_raw.pkl', 'rb') as f:
        out = pickle.load(f)

    with open('egap_raw.pkl', 'rb') as f:
        e_gap_raw = pickle.load(f)

    round_idx = 1
    for i in race_id:
        # identify round
        matched_round = next(
            (key for key, ids in round.items() if i in ids), None
        )

        # load new race
        df = run_fetch(fetch_race_data, i)
        
        df = df[columns]
        df['race_id'] = np.zeros(len(df)) + i

        res = out[matched_round]
        res = res.rename(columns={'time'+matched_round[-1]: 'time'})
        res = pd.concat([res, df], ignore_index=True)

        res = res.loc[res.groupby('zwift_id')['time'].idxmin()].reset_index(drop=True)

        res = res.rename(columns={'time': 'time'+matched_round[-1]})

        out[matched_round] = res

        res_egap = e_gap_raw[matched_round]
        res_egap = res_egap.rename(columns={'time'+matched_round[-1]: 'time'})
        res_egap = pd.concat([res_egap, df], ignore_index=True)

        res_egap = res_egap.rename(columns={'time': 'time'+matched_round[-1]})

        e_gap_raw[matched_round] = res_egap

        # round = int(matched_round[-1])
    while round_idx <= len(round):
        gc_cols.append('time'+str(round_idx))
        round_idx = round_idx + 1

    with open('gc_raw.pkl', 'wb') as f:
        pickle.dump(out, f)

    with open('egap_raw.pkl', 'wb') as f:
        pickle.dump(e_gap_raw, f)

    # manual results are added after saving, so the pickles only hold ZwiftPower data
    out, e_gap_raw = add_manual_results(out, e_gap_raw)

    gc_cols = list(dict.fromkeys(gc_cols))

    all_rounds = [
        df[df.columns.intersection(gc_cols)] # Only take columns that exist in THIS df
        for key, df in out.items()
        if key != 'GC' and not df.empty
    ]

    all_gc_rows = pd.concat(all_rounds, ignore_index=True)
    time_cols = [c for c in all_gc_rows.columns if c.startswith('time')]
    assert all_gc_rows.groupby('zwift_id')[time_cols].count().max().max() <= 1

    pen_counts = (
        all_gc_rows
        .groupby(['zwift_id', 'pen'])
        .size()
        .reset_index(name='count')
    )

    gc_pen = (
        pen_counts
        .groupby('zwift_id')
        .apply(choose_pen, include_groups = False)
        .reset_index(name='pen')
    )

    gc_base = (
        all_gc_rows
        .groupby('zwift_id', as_index=False)
        .agg({
            'category': 'first',
            'name': 'first',
            'team_name': 'first',
            'age': 'first',
            **{c: 'min' for c in time_cols}   # keep round times
        })
    )

    gc = (
        gc_base
        .merge(gc_pen, on='zwift_id', how='left')
        .sort_values(by='pen', key=lambda s: s.map(pen_rank), ignore_index=True)
    )

    gc['races'] = gc[time_cols].count(axis=1)
    gc['distance raced'] = gc['races'] * STAGE_DISTANCE_KM

    # calculate offsets
    gc['total_time'] = gc[time_cols].sum(axis=1)

    gc['time_offset'] = np.zeros(len(gc))
    gc.loc[gc['races'] == gc['races'].max(),'time_offset'] = gc['total_time'] - gc.loc[gc['races'] == gc['races'].max()].groupby('pen')['total_time'].transform('min')
    gc.loc[gc['races'] < gc['races'].max(), 'time_offset'] = np.nan

    gc.sort_values(by = ['pen', 'races', 'total_time'], ascending = [True, False, True], 
                ignore_index=True, inplace = True)

    # gc = add_velo(gc)

    out['GC'] = gc[['zwift_id', 'pen', 'category', 'age', 'name', 'team_name', 'total_time', 'time_offset', 'races', 'distance raced']]

        #### eGAP ####
    e_gap = {}

    max_race_ids = out['GC'].loc[out['GC']["races"] == out['GC']["races"].max(), "zwift_id"]

    for key, df in e_gap_raw.items():
        if df.empty:
            continue
            
        df_filtered = df[df["zwift_id"].isin(max_race_ids)].copy()
        
        if key != "GC":
            # Determine the round number dynamically (e.g., "Round 1" -> "1" -> "time1")
            round_num = key.split()[-1]
            time_col = f"time{round_num}"
            
            rtype = race_type.get(key, "scratch")
            
            if rtype == "TT":
                # Group by 'pen' and subtract the min round time within that pen
                min_times = df_filtered.groupby('pen')[time_col].transform('min')
                df_filtered['e_gap'] = df_filtered[time_col] - min_times
                
            elif rtype == "scratch":
                # Group by both 'pen' and 'race_id' and subtract the winning race time
                min_times = df_filtered.groupby(['pen', 'race_id'])[time_col].transform('min')
                df_filtered['e_gap'] = df_filtered[time_col] - min_times

            df_filtered = df_filtered.loc[df_filtered.groupby('zwift_id')['e_gap'].idxmin()].reset_index(drop=True)

            e_gap[key] = df_filtered

    # match "all" mode: only riders who have completed every stage are in the eGap table
    e_gap['GC'] = out['GC'][out['GC']["zwift_id"].isin(max_race_ids)].copy()
    egap_totals = (
        pd.concat([
            df[['zwift_id', 'e_gap']] 
            for k, df in e_gap.items() 
            if k != 'GC' and 'e_gap' in df.columns
        ])
        .groupby('zwift_id', as_index=False)['e_gap']
        .sum()
    )

    # Merge the accumulated total into the GC DataFrame
    e_gap['GC'] = e_gap['GC'].merge(egap_totals, on='zwift_id', how='left')

    e_gap['GC'] = e_gap['GC'][['zwift_id', 'pen', 'category', 'age', 'name', 'team_name', 'e_gap', 'total_time']]


    #### TEAM GC ######
    teams = gc['team_name'].unique()

    team_gc = {}
    team_gc_cols = ['pen','team_name']

    for idx, key in enumerate(round):
        rows = []
        if key != "GC" and not out[key].empty:
            df = out[key]
            time_col = f"time{idx+1}"

            for (pen, team), g in df.groupby(['pen', 'team_name']):
                if len(g) >= 3:
                    if len(team)>0:
                        team_time = g[time_col].nsmallest(3).sum()
                        rows.append({
                            'round': key,
                            'pen': pen,
                            'team_name': team,
                            f'time{idx+1}': team_time,
                            f'racers{idx+1}': 3,
                        })
                else:
                    if len(team)>0:
                        team_time = g[time_col].sum()
                        rows.append({
                            'round': key,
                            'pen': pen,
                            'team_name': team,
                            f'time{idx+1}': team_time,
                            f'racers{idx+1}': len(g),
                        })

            team_gc_cols.append(f"time{idx+1}")
            team_gc_cols.append(f"racers{idx+1}")

        team_gc[key] = pd.DataFrame(rows)

    all_rounds = [
        df[df.columns.intersection(team_gc_cols)] # Only take columns that exist in THIS df
        for key, df in team_gc.items()
        if key != 'GC' and not df.empty
    ]

    if len(all_rounds) > 0:
        all_team_rows = pd.concat(all_rounds, ignore_index=True)
        time_cols = [c for c in all_team_rows.columns if c.startswith('time')]
        racer_cols = [c for c in all_team_rows.columns if c.startswith('racers')]
        # assert all_team_rows.groupby('team_name')[time_cols].count().max().max() <= 1

        pen_counts = (
            all_team_rows
            .groupby(['pen', 'team_name'])
            .size()
            .reset_index(name='count')
        )

        gc_team = (
            all_team_rows
            .groupby(['team_name', 'pen'], as_index=False)
            .agg({
                **{c: 'min' for c in time_cols},     # Keep round times (minimum time)
                **{c: 'first' for c in racer_cols}  # Copy across racer data
            })
        )

        gc_team['racers'] = gc_team[racer_cols].sum(axis=1)
        gc_team['total_time'] = gc_team[time_cols].sum(axis=1)

        gc_team['time_offset'] = np.zeros(len(gc_team))
        gc_team.loc[gc_team['racers'] == gc_team['racers'].max(),'time_offset'] = gc_team['total_time'] - gc_team.loc[gc_team['racers'] == gc_team['racers'].max()].groupby('pen')['total_time'].transform('min')
        gc_team.loc[gc_team['racers'] < gc_team['racers'].max(), 'time_offset'] = np.nan

        gc_team.sort_values(by=['pen', 'racers', 'total_time'], ascending=[True, False, True], 
                    ignore_index=True, inplace=True)

        # 1. Interleave time_cols and racer_cols (e.g., time1, racers1, time2, racers2)
        alternating_cols = [col for pair in zip(time_cols, racer_cols) for col in pair]
        
        # 2. Define your base columns
        base_cols = ['pen', 'team_name', 'total_time', 'time_offset', 'racers']
        
        # 3. Combine them to slice the DataFrame
        team_gc['GC'] = gc_team[base_cols + alternating_cols]
    else:
        team_gc['GC'] = pd.DataFrame()

    # #### ISOLATE THE SPRINT AND KOMS FOUND IN THE RACES ####
    sprint = gc[["zwift_id", "pen", "category", "name", "team_name", "races"]].copy()
    KQOM = gc[["zwift_id", "pen", "category", "name", "team_name", "races"]].copy()

    with open('prime_raw.pkl', 'rb') as f:
        names, race_sprint = pickle.load(f)

    
    for i in args.races:
        # match "all" mode: no sprint/KQOM scoring in TT rounds
        matched_round = next((key for key, ids in round.items() if i in ids), None)
        if race_type.get(matched_round) == "TT":
            continue

        race_sprint[i] = run_fetch(fetch_prime_data, i)

        if len(race_sprint[i])>0.0:
            for k in range(len(race_sprint[i][0]['sprints'])):
                name = race_sprint[i][0]['sprints'][k]['name']
                if name not in names:
                    names.append(name)

    with open('prime_raw.pkl', 'wb') as f:
         pickle.dump([names, race_sprint], f)

    sprints = [x for x in names if x in sprint_list or 'Sprint' in x]
    kqoms = [x for x in names if x in KQOM_list or 'KOM' in x]
    for x in names:
        if "Sprint" in x:
            sprint_list.update({x: [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]})
        if "KOM" in x:
            KQOM_list.update({x: [20,18,16,14,12,10,9,8,7,6,5,4,3,2,1]})
    sprint[sprints] = 0.0
    KQOM[kqoms] = 0.0

    sprint = sprint.loc[sprint['races'] == np.nanmax(sprint['races'])].reset_index(drop = True)
    KQOM = KQOM.loc[(KQOM['races'] == np.nanmax(KQOM['races']))].reset_index(drop = True)

    race_round = {r: key for key, ids in round.items() for r in ids}

    for race_key, race in race_sprint.items():
        key = race_round.get(race_key)
        if key is None or out[key].empty:
            continue
        # race each rider's fastest finish came from in this round (out keeps only that ride)
        fastest_race = out[key].set_index('zwift_id')['race_id']

        for i in range(len(race)):
            rider = race[i]['zwift_id']
            # only use segment times from the race of the rider's fastest finish
            if fastest_race.get(rider) != race_key:
                continue

            for k in race[i]['sprints']:
                if k['name'] in sprint.columns:
                    if len(sprint.loc[sprint['zwift_id'] == rider, k['name']]) > 0.0:
                        if sprint.loc[sprint['zwift_id'] == rider, k['name']].values[0] == 0.0:
                            sprint.loc[sprint['zwift_id'] == rider, k['name']] = k['msec']
                        else:
                            sprint.loc[sprint['zwift_id'] == rider, k['name']] = np.nanmin([sprint.loc[sprint['zwift_id'] == rider, k['name']].values[0],k['msec']])      
                if k['name'] in KQOM.columns:
                    if len(KQOM.loc[KQOM['zwift_id'] == rider, k['name']]) > 0.0:
                        if KQOM.loc[KQOM['zwift_id'] == rider, k['name']].values[0] == 0.0:
                            KQOM.loc[KQOM['zwift_id'] == rider, k['name']] = k['msec']
                        else:
                            KQOM.loc[KQOM['zwift_id'] == rider, k['name']] = np.nanmin([KQOM.loc[KQOM['zwift_id'] == rider, k['name']].values[0],k['msec']])

    sprint = sprint.replace(0.0, np.nan)
    KQOM = KQOM.replace(0.0, np.nan)

    #### Create final sprint and KQOM tables for export ####
    for s in sprint_list.keys():
        if s in sprint:
            sprint = assign_points(sprint, s, sprint_list[s])

    if "Total Points" in sprint.columns:
        sprint = sprint.drop(columns="Total Points")

    sprint['Total Points'] = sprint.loc[:,sprint.columns.str.contains("points")].sum(axis = 1)
    sprint = sprint[list(sprint.columns[:5]) + ["Total Points"] + list(sprint.columns[5:-1])]
    sprint = sprint.sort_values(['pen', 'Total Points'], ascending = [True,False])

    for k in KQOM_list.keys():
        if k in KQOM:
            KQOM = assign_points(KQOM, k, KQOM_list[k])

    if "Total Points" in KQOM.columns:
        KQOM = KQOM.drop(columns="Total Points")

    KQOM['Total Points'] = KQOM.loc[:,KQOM.columns.str.contains("points")].sum(axis = 1)
    KQOM = KQOM[list(KQOM.columns[:5]) + ["Total Points"] + list(KQOM.columns[5:-1])]
    KQOM = KQOM.sort_values(['pen', 'Total Points'], ascending = [True,False])

final = {}
final['GC'] = out['GC']
final['e_gap'] = e_gap['GC']
final['Team GC'] = team_gc['GC']
final['Sprints'] = sprint
final['KQOM'] = KQOM 
for r in out:
    final[r] = out[r]

for f in final:
    final[f] = final[f].fillna(0.0)
    for k in final[f].columns:
        if 'time' in k:
            final[f][k] = final[f][k].apply(format_seconds)
        elif 'e_gap' in k:
            final[f][k] = final[f][k].apply(format_seconds)
    
    if "races" in final[f]:
        final[f].loc[final[f]['races'] < np.nanmax(final[f]['races']), 'time_offset'] = np.nan


with pd.ExcelWriter("TNP500.xlsx") as writer:
    for sheet, df in final.items():
        df.to_excel(writer, sheet_name=sheet, index=False)
