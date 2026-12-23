# SolarEdge V2

A Home Assistant custom integration for SolarEdge's Monitoring API v2.

**Partly unverified:** SolarEdge's API documentation could not be read, so the
requests follow third-party clients, and some sensors rely on guessed response
formats.

## Setup
1. At developer.solaredge.com, with your mySolarEdge account, create an app: service
   Monitoring API, access type Site Access, scopes `SITE_DATA` and `DEVICE_DATA`.
   Register `https://my.home-assistant.io/redirect/oauth` as its redirect URI.
2. Copy `custom_components/solaredge_v2` into your Home Assistant's
   `custom_components` folder and restart.
3. Add the **SolarEdge V2** integration and enter a name (used in the sensor
   names), the client ID and the secret.
4. Open the sign-in link, allow access, then paste the address of the page you land
   on. That page may show an error; the address is what matters.

## Sensors
- **Lifetime energy**: add it to the Energy dashboard as solar production.
- **Energy today**: read from SolarEdge every hour. Don't add it to the Energy
  dashboard too, or production is counted twice.
- **Current power**: the inverters' average output in their latest quarter hour,
  all inverters added up. It follows the inverter reading, so with batteries or
  meters enabled it is renewed every second or third hour; each day starts with
  the inverters. It is 0 from midnight to the day's first poll.
- **Open alerts**: read once a day.
- **Credits left**: how many API credits your SolarEdge account can still use in
  this billing cycle. Read with every poll; reading it costs no credit.
- **Daily values** (alerts and those marked daily below) are read with the day's
  last poll, so they include that day. If it is missed, the next poll reads them.
  Month and year energy show 0 from the start of a new month or year until then.
- **Inverters, Batteries, Meters**: how many there are; each one's details and
  latest readings are in the sensor's attributes. Batteries and Meters are disabled
  by default; enable them if you have one.
- **More sensors**, all created at setup and unavailable until your site reports a
  value: use of the production and consumption (hourly), and month and year energy,
  CO2 saved, equivalent planted trees, peak power and
  status (daily). Many of these responses are unverified; a sensor that stays
  unavailable may need a fix. The self-consumed, exported, stored and consumption
  sensors need a meter or battery and are disabled by default. If SolarEdge sends no
  specific yield, it is the lifetime energy divided by the peak power SolarEdge lists.

Everything is read once at setup; after that, requests are made at :55 while the sun
is up. A restart shows the saved values, and reads at once only what has none yet,
such as a sensor you have just enabled. A request is left out while all the sensors it feeds are disabled. With the
integration's "enable polling for changes" system option off, no further polls are
made.

A failed request is tried again after 1, 2, 4, 8... minutes, until the next poll
would come first. A request SolarEdge refuses is not retried: it is asked again
when it is next due. The same goes for requests refused because the month's
credits are used up.

## Credits
With thanks to these projects, whose code showed how SolarEdge's API works:

- [SolarEdge ONE](https://github.com/CathalOConnorRH/ha-solaredge-one) and its
  [API client](https://github.com/CathalOConnorRH/solaredge-v2) by CathalOConnorRH
- [ha-solaredge-v2](https://github.com/strm-stake/ha-solaredge-v2) by strm-stake

SolarEdge and its logo are trademarks of SolarEdge Technologies. This integration
is not affiliated with or endorsed by SolarEdge.

## Development

Create an environment with the Python version the latest Home Assistant requires:

```sh
uv venv .venv --python 3.14 --link-mode=copy
uv pip install -r requirements_test.txt
python -m pylint custom_components tests
python -m pytest
```
