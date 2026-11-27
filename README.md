# Load Detective

Estimates what's running in your house from a single whole-home power sensor
(here, the Powerwall's home load), Sense-style but local.

It works in two layers:

1. **Watched devices.** Things Home Assistant already knows are on or off:
   the thermostat, dehumidifier, TVs, lights. Each one's wattage is learned
   from how much the home load jumps when it switches. While it's on, that
   power is credited to it.
2. **Pattern rules** for what's left, appliances Home Assistant can't see:

| Appliance | What it looks for |
|---|---|
| Water heater element | Flat step of about +4.4 kW that holds 5+ minutes |
| Dryer | 25+ minutes of big on/off swings (about +2.6 / +5.2 kW) every minute or two |
| Range / cooking | Bursts above about +0.9 kW lasting more than a few minutes |
| Coffee maker | Morning bursts (5–10 am) of about +1.5 kW, under 3.5 minutes |
| Toaster oven | Morning bursts of 3.5–20 minutes |
| Small appliance | Short bursts outside the morning (microwave, kettle, hair dryer) |
| Always on | Trailing low point of the signal (rack, fridge, standby loads) |
| Other | Everything left over |

The rules were tuned on 10 days of 30-second Powerwall data from one house,
so other homes' appliances may need different thresholds.

## Install (HACS)

1. In Home Assistant, open **HACS** → ⋮ (top right) → **Custom repositories**.
2. Repository: `https://github.com/enunes19/Load-Detective`, type
   **Integration** → **Add**.
3. Search HACS for **Load Detective** → **Download**.
4. Restart Home Assistant (Settings → System → power icon → Restart).

## Set up

1. **Settings → Devices & services → Add integration → Load Detective.**
2. Pick the home power sensor. Load Detective suggests the one that looks like
   a whole-home sensor (names with home, house, load or total score well; solar,
   battery and grid sensors don't) and refuses a sensor that is unavailable or
   isn't a power sensor. For a Powerwall that's the home load sensor
   (the Tesla integration names it like `sensor.<site name>_load_power`).
3. Pick the devices to watch. Thermostats that report `hvac_action` and
   dehumidifiers are pre-selected; untick any you don't want. Everything on this screen is optional: the
   built-in appliance rules work with no devices at all, and you can add
   devices later with **Configure**.
   - **Sections:** the form is split into collapsible sections, so a long
     device list stays tidy: **Heating and cooling** (air conditioners,
     thermostats), **Air quality and humidity** (purifiers, dehumidifiers,
     fans), **Lighting**, **TVs and media**, **Other devices** (smart plugs,
     chargers, pumps), **Whole groups**, **Fuel heating system**,
     **Learning** and the advanced thresholds. Sections that already hold
     devices open by themselves. Each device gets its own sensors; thermostats
     get three: heating, cooling and fan.
   - **Network and IoT gear:** routers, access points, switches, NAS boxes,
     hubs and anything else that is always on. It never turns on and off, so
     its watts can't be learned: enter them on the next screen (spec sheet or
     adapter label). Pick any entity that shows the gear is up, such as a
     device tracker, a connectivity sensor or a PoE port switch. It counts as
     on while that entity is up and off if it says `off` or `not_home`. Its
     watts come out of **Always on**, and one **Network and IoT gear** sensor
     adds the group up. Always-on gear was already in **Always on**, so this
     splits that number into named parts; **Other** barely changes.
   - **Devices that measure their own power:** smart plugs, UPSes, PoE
     switches and anything else with a power sensor in W or kW. Pick the power
     sensor itself. Its reading is used as it is, with no estimate, and it
     comes out of **Always on** and **Other** the same way. A sensor that goes
     unavailable counts as zero.
   - **Watts for new devices:** after you add devices, a short screen asks for
     the watts of each new one. Leave 0 and it is learned (not possible for
     always-on gear); lights are filled with a typical bulb.
   - **Known wattages:** tick **Add or change known wattages next** and a
     second screen opens. Pick the device from the list (a light, TV, fan,
     thermostat), say how many there are and the watts of each. For six 9 W
     bulbs on one switch, choose the light, enter 6 and 9. Leave the watts at 0
     and a typical value for that kind of device is filled in (LED bulb 9 W,
     TV 100 W, fan 50 W) for you to adjust. Tick **Add another** to keep going,
     or tick entries under **Remove these** to delete them.
   - **Days of history:** how far back to learn from at startup (default 7).
   - **Detection thresholds (advanced):** a collapsed section; see
     [Tuning the pattern rules](#tuning-the-pattern-rules).

To change the list later, use the integration's **Configure** button.
What was learned is saved and kept across restarts, reloads and Configure
changes, so learning does not start over.

All sensors appear under one **Load Detective** device. The **Other** sensors
(whatever isn't explained) are hidden from generated dashboards by default,
and **Learned devices** is a diagnostic entity. Both still work and can be
shown from their entity settings.

### If you rename an entity

Renaming the home power sensor, a watched device or a boiler zone updates
Load Detective's saved setup automatically. A renamed watched device keeps
what was learned. Its own power and energy sensors are recreated under the new
name, though, so that device's energy total starts again.

### Sensor names

Energy sensors are named for the appliance ("Dryer", "Range / cooking"), so
that's what the Energy dashboard shows. Power sensors add "power". Watched
devices use their own Home Assistant name, with the thermostat split into
"heating", "cooling" and "fan". Rename the device in Home Assistant and its
sensors follow. To override any single name, open the sensor → ⚙ → Name.

Entity IDs start with the integration name so they can't collide with other
integrations. Power sensors end in `_power` and energy sensors in `_energy`:

| Name | Entity ID |
| ---- | --------- |
| Dryer power | `sensor.load_detective_dryer_power` |
| Dryer (energy) | `sensor.load_detective_dryer_energy` |
| Always on power | `sensor.load_detective_always_on_power` |
| Activity | `sensor.load_detective_activity` |
| Learned devices | `sensor.load_detective_learned_devices` |
| Boiler heating hours | `sensor.load_detective_boiler_hours` |

The appliance part is `water_heater`, `dryer`, `range`, `coffee_maker`,
`toaster_oven`, `small_appliance`, `always_on` or `other`. A watched thermostat
looks like `sensor.load_detective_climate_<name>_heating_power`.

If you installed before these IDs were introduced, your existing sensors keep
the IDs they had (for example `sensor.dryer`). Rename them in the entity
settings, or remove and re-add the integration to get the new ones.

## Different kinds of home

Load Detective was built on one house (electric water heater and dryer, solar
and a Powerwall, an oil boiler). Here is what to change for yours.

**The power sensor must be the home's total use.** For a Powerwall that is the
home (load) power, not the grid or site power. Net grid power (import minus
export) goes negative when solar is exporting, which hides what the house is
using. Setup refuses a sensor that is reading below zero, and a Repairs notice
appears if an existing one goes negative.

**Gas dryer or gas water heater.** Load Detective finds appliances by how much
power they draw, so a gas dryer (only the drum motor, about 300 to 500 W) or a
gas water heater can't be found. On the setup screen, untick them under *Which
of these are electric?* Their rules turn off, their sensors are hidden, and a
gas dryer's motor will show up under unknown recurring loads instead.

**Not in the US.** Electric water heaters and dryers draw different amounts on
230 V (in many countries a heater is about 3 kW, and an electric kettle at 2 to 3
kW looks like cooking). The defaults suit North American 240 V appliances. Under
*Detection thresholds* you can change the sizes, or run **Teach it** while the
appliance is on and Load Detective measures it for you. Wattages in kW or W
both work.

**No boiler or stove.** Leave Heating system empty: no heating or fuel sensors are created.
Use `dashboards/load-detective.yaml`. A boiler has its own dashboard file,
`dashboards/load-detective-boiler.yaml`.

**Heating.** Heat pumps, mini-splits, electric baseboard and gas furnaces all
work through their thermostat or climate entity, as long as it reports
`hvac_action` (heating, cooling, idle). Thermostats that do are ticked for you
in setup. Anything else can be added by hand under Devices, or given a known
wattage.

**Other fuels and units.** Pick your fuel and unit under *Fuel and the unit you
measure it in*: litres or gallons, therms, ccf or cubic metres, pounds,
kilograms or bags. Deliveries, tank size and rate are typed in that unit and
the sensors show it.

## What to expect in the first week

Right after setup, the appliance rules start working from your last few days
of history. A one-time notification in Home Assistant says the same thing:

- **Right away:** water heater, dryer, cooking and always-on estimates.
- **Day one or two:** big watched devices (furnace blower, AC, dehumidifier)
  get a learned wattage.
- **A few weeks:** 30–50 W devices. Single LED bulbs usually never do; give
  those a wattage under **Known wattages**.
- Energy totals lag about 15 minutes and are never revised.

To watch progress, open the **Load Detective learned devices** sensor. Its
`devices` attribute lists each device's status (learning, learned, too small
to measure, not switching, fixed).

## What you get

- **Pattern appliances:** a power (kW, live) and energy (kWh, running total)
  sensor for each row in the table above.
- **Each watched device:** a power and energy pair.
- **Each group:** one combined pair, e.g. "All lights."
- **Activity:** what's running now, with a `recent_events` attribute
  listing the last 15 pattern events.
- **Learned devices:** how many devices have a wattage. Its `devices`
  attribute shows, for each one, the learned watts, the uncertainty, how
  many switches were measured, and a status:

| Status | Meaning |
|---|---|
| learned | Wattage known; it's being credited |
| learning | Not enough clean switches yet |
| too small to measure | 40+ switches and still lost in the noise (most single LED bulbs) |
| not switching | Never seen turning on and off (speakers that sit at "idle") |
| fixed | You gave it a wattage |

A device only gets credited once it's learned or fixed. Until then its usage
stays in the pattern layer or Other.

### Heating system and fuel (boiler, furnace, pellet stove)

If you burn something to heat your home, put what calls for heat under
**Heating system** in the setup screen, not under Devices. That can be:

- the thermostats of an oil, gas or propane **boiler or furnace** (every zone
  of a multi-zone system; the system counts as one appliance that runs
  whenever any zone calls for heat), or
- the **on/off switch** (or a binary sensor, input boolean or fan) of a
  **pellet stove**, or of a furnace that has no thermostat in Home Assistant.

A thermostat or switch listed in both places is only counted as the heating
system. Then choose your **fuel and unit** (heating oil in gallons or litres,
propane, natural gas in therms, ccf or cubic metres, or wood pellets in pounds,
kilograms or 40 lb bags).

You get:

| Sensor | What it is |
|---|---|
| Boiler / Boiler power | Electricity for the burner or blower, pumps and stove fans |
| Boiler heating hours | Running total of hours the system was calling for heat |
| Boiler *fuel* used | Running total of fuel burned, in your unit (an estimate) |
| Boiler *fuel* energy | The same fuel in kWh, for the Energy dashboard's Gas slot |
| Boiler *fuel* since last delivery | Fuel burned since your last fill-up or bill |
| Boiler *fuel* remaining | Tank or storage size minus that (only if you enter a size) |
| Boiler *fuel* per heating hour | The rate behind the estimate, with how it was worked out |

(*fuel* is oil, propane, gas or pellets. The sensor IDs keep the word `oil`
whatever the fuel, so existing dashboards keep working, and you can rename the
heating system under **Heating system name**.)

Energy contents are typical values: heating oil 40.6 kWh per gallon, propane
26.8 kWh per gallon, natural gas 29.3 kWh per therm, pellets about 2.2 kWh per
pound. Gas varies by region and pellets by brand, so treat the kWh figure as
approximate.

**Pellet stoves.** Fuel use depends on the burn level, not only the hours, so
the estimate is rougher than for an oil burner. Run it for a few bag changes
and it settles. Enter each purchase or bag change as a delivery (`2026-11-03:
3 bags`). The electricity shown is the stove's average draw while it is on,
including the igniter and fans.

**Natural gas.** Bills cover a period rather than a delivery. Enter each bill
as its date and the amount used in that period (`2026-11-03: 55 therms`); it is
treated as the fuel burned since the previous entry.

**How the fuel estimate works.** Fuel burned = heating hours × fuel per
heating hour. Enter your deliveries in the setup screen, one per line, in
the unit you chose:

```
2026-10-14: 151.2
2026-11-19: 138.7
```

A fill-up's amount is what was burned since the previous fill-up. Once two
deliveries bracket a stretch where heating hours were tracked (at least half
of it), the rate is worked out from them. Each new delivery you add refines
it. Until then, the oil sensors stay empty, unless you enter a rate yourself
(for example nozzle size × about 0.5–0.7 for the share of each call the
burner actually fires).

Heating hours are saved, survive restarts, and gaps while Home Assistant was
off are filled in from history. Each thermostat must report `hvac_action`
(heating / idle).

**Electricity.** The burner cycles on and off inside each call for heat, so
the boiler's wattage is learned from how much the load drops when the last
zone stops calling, averaged over many calls. That gives the average draw
over a call rather than the peak.



For anything slow to learn (a TV used once a day) or too small to measure
(individual bulbs), enter it in the setup screen's wattage box, one per line:

```
media_player.living_room_tv: 110
light.porch: 9
climate.thermostat|cooling: 3000
```

The last line shows the mode-specific form for thermostats.

### Energy dashboard

Settings → Dashboards → Energy → Individual devices → add the `..._energy`
sensors you want. Skip **Other**: Home Assistant already shows what's left as
"untracked." History starts from install.

## Dashboard

[`dashboards/load-detective.yaml`](dashboards/load-detective.yaml) is a ready
made dashboard with three views: what's running now, daily trends by appliance,
and what has been learned (with unknown loads and the Teach it buttons). It uses
only built-in cards. If you set up a Heating system, add
[`dashboards/load-detective-boiler.yaml`](dashboards/load-detective-boiler.yaml)
the same way as a second dashboard, for fuel and heating hours.

1. Settings → Dashboards → Add dashboard → New dashboard from scratch.
2. Open it, then ⋮ → Raw configuration editor.
3. Paste the file's contents and save.

## Blueprints

Two automation blueprints turn the sensors into notifications. Import one with
its button, then create an automation from it (Settings → Automations →
Create → Use a blueprint).

- **Appliance finished** ("the dryer is done"). Watches the activity sensor, so
  no smart plug is needed. Pick the appliance, how many quiet minutes mean it's
  finished, and your own action (a phone notification, a speaker). Your action
  can use `{{ appliance }}`, `{{ cycle_minutes }}` and `{{ cycle_kwh }}`.
  [![Import](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fenunes19%2FLoad-Detective%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fload_detective%2Fappliance_finished.yaml)
- **Oil tank running low.** Alerts when the estimated oil left drops below a
  level you choose. It needs an oil tank size in the settings, which creates the
  "oil remaining" sensor.
  [![Import](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fenunes19%2FLoad-Detective%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fload_detective%2Foil_low.yaml)

A cycle is only announced once the pattern rules have recognised it (a dryer
needs about 25 minutes of its on/off swings), so short runs never trigger it.

## How live updates work

- Every 30 seconds it classifies the last 6 hours.
- Each switch of a watched device is measured about 7 minutes later, once
  the "after" reading is in, so learning keeps improving on its own.
- Switches that happen within a few minutes of another watched switch (a
  lighting scene, say) are skipped, since they can't be separated.
- A new water heater run shows after it has held for about 5 minutes. Until
  then it is reported as Other, so the display doesn't flash a wrong label.
- Energy sensors count each sample once it's 15 minutes old, when every rule
  has seen enough to be sure. Totals lag 15 minutes but don't get revised.

## Tuning the pattern rules

The rules were tuned on one house, so your appliances may sit on different
thresholds. Open the integration's **Configure** button and expand
**Detection thresholds (advanced)**:

| Setting | What it controls |
| ------- | ---------------- |
| Water heater: smallest / largest step, shortest run | The size and length of the element's flat step |
| Dryer: swing size, minimum peak, shortest cycle | How big and long the on/off swings must be |
| Cooking and small appliances: burst threshold | Where a burst of power starts counting |
| Coffee maker / toaster oven: longest burst | How short a burst must be to count as each |
| Morning window | The hours when a short burst is a coffee maker or toaster oven |

Only values you change are saved, so you keep picking up improved defaults for
everything else. The setup screen refuses combinations that can't work (a
minimum above its maximum, a reversed morning window). Changes apply from then
on; energy already counted isn't revised.

To find good values without trial and error in Home Assistant, try them on your
own history first (next section).

## Checking the rules against your own history

`tools/backtest.py` runs the pattern rules on your home load history (it
doesn't include watched devices). It reads either a History panel CSV export
or the integration's diagnostics file, which is easier:

1. Settings → Devices & services → Load Detective → ⋮ → **Download diagnostics**.
2. Run the tool on that file. It picks up your time zone and any thresholds
   you changed.

```bash
python3 tools/backtest.py load_detective-diagnostics.json --events
python3 tools/backtest.py history.csv                   # daily kWh per appliance
python3 tools/backtest.py history.csv --day 2026-11-19  # that day's events
python3 tools/backtest.py history.csv --out labeled.csv # per-sample output
python3 tools/backtest.py history.csv --set dryer_min_minutes=20 --set burst_on_kw=1.1
```

`--set` tries a threshold without touching Home Assistant, using the same names
as the setup screen (the list is `THRESHOLD_SPECS` in `classifier.py`). Run the
tests with `python3 -m unittest discover tests`; they need no Home Assistant.

## Teach it

If your dryer or water heater isn't recognised, run it, then call the service
`load_detective.teach_appliance` (or press the **Teach** buttons on the
dashboard's Devices view) while it is running or just after it finishes:

```yaml
action: load_detective.teach_appliance
data:
  appliance: dryer   # or water_heater
  minutes: 90        # how far back to look (15 to 360)
```

Load Detective measures that cycle and adjusts the rule's thresholds for your
home. It only acts if the appliance isn't already recognised in that window,
the dryer rule is only ever loosened, and every value stays inside the ranges
of the Configure screen, where you can see or undo it. If it can't find a
clear cycle, it says why. Energy already counted isn't revised.

## Unknown recurring loads: refrigerators, pumps, dishwashers

Load Detective also looks for loads nobody told it about. It watches for
**pulses**: the home load steps up by some amount, then steps back down by about
the same amount a few minutes to a few hours later. Pulses of about the same
size are grouped. A group that keeps coming back is reported on the **Unknown
loads** sensor (and the dashboard's Devices view), with its size, how long it
runs, how often, and a rough kWh per day:

- **Cycling** loads run around the clock, like a refrigerator, freezer, sump or
  well pump. They show up after about a day.
- **Recurring** loads come back day after day, like a dishwasher, a washer or a
  charger. They show up after a few days.

It looks back over your last few days of history when it starts, so you don't
begin from zero. When something new turns up you get one notification (at most
every 12 hours).

**Name it** and it gets its own power and energy sensors, and its energy comes
out of Other. In Developer tools > Actions, call:

```yaml
action: load_detective.name_load
data:
  watts: 140        # the size shown in the list; the closest match is used
  name: Beer fridge
```

`load_detective.remove_named_load` undoes it. Energy counted before you named
it isn't revised.

Honest limits:

- Steps smaller than about 90 W are lost in the sensor's wobble, so very small
  loads can't be found. Two loads of nearly the same size are treated as one.
- It finds loads that switch on and off. A load that is always on stays in
  **Always on**.
- The 4.4 kW water heater element and the dryer are left to their own rules.
- It has been tested on simulated data, not yet on real fridge data. If it
  finds nothing, or finds something odd, download diagnostics (the file lists
  what it found) and open an issue.

## Troubleshooting and diagnostics

Load Detective says so in **Settings → System → Repairs** when something can't
work, instead of failing quietly. Each notice appears after the problem has
lasted 15 minutes and clears by itself once it's fixed:

- **Home power sensor is unavailable:** it stopped reporting.
- **Home power sensor has an unexpected unit:** it isn't in W or kW.
- **A thermostat can't tell Load Detective when it is heating or cooling:** it
  has no `hvac_action` attribute, so nothing can be learned from it.

If an appliance lands under the wrong label, download the diagnostics file
(Settings → Devices & services → Load Detective → ⋮ → **Download diagnostics**)
and attach it to an [issue](https://github.com/enunes19/Load-Detective/issues).
It holds your settings, what was learned, recent events and the last 24 hours
of the home power sensor, plus the entity IDs of the devices you watch. There
are no passwords or tokens, but look it over before posting it publicly.

## Known limits

- The Powerwall reading wobbles by about ±50 W, so a device needs to switch
  many times to be learned. Big loads (furnace blower, AC, dehumidifier)
  learn within a day or two; 30–50 W devices take a few weeks; single LED
  bulbs usually never do. Use `watts:` for those.
- Dimmable lights are treated as full power when on.
- Lights changed together by a scene are skipped for learning. Set `watts:`
  if your lights mostly change in scenes.
- New entities in a group are picked up at the next restart or reconfigure.
- The thermostat needs an `hvac_action` attribute (most do). Without it,
  heating and cooling can't be told apart and nothing is learned for it.
- For a heat pump water heater, only its 4.4 kW elements are detected. Its
  compressor runs (a few hundred watts) mostly land in Other; a compressor
  rule needs data with the compressor running.
- Range and toaster oven are told apart by time of day and length. A long
  midday oven bake and a dishwasher's heating cycle can both land in Range.
