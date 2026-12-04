/* Sunrise and sunset: the NOAA solar calculator's algorithm (Jean Meeus,
 * "Astronomical Algorithms"), with the standard 0.833° allowance for
 * refraction and the sun's radius. No network, no key. Pure functions.
 *
 * sunTimes(date, lat, lng) gives the moments as Date objects (absolute
 * instants). They are shown in the place's own clock: zoneFor() guesses its
 * IANA time zone from the entry's country code (and, for the few countries
 * that span several zones, its longitude), and Intl applies daylight saving.
 * Without a country code (or for one not in the table) the nautical zone of
 * the longitude is used (UTC offset = longitude / 15, rounded), which is
 * usually within an hour of the real clock; the label then says "~UTC±n". */

const rad = (d) => d * Math.PI / 180;
const deg = (r) => r * 180 / Math.PI;

function julianDay(y, m, d) {
  if (m <= 2) { y -= 1; m += 12; }
  const a = Math.floor(y / 100);
  return Math.floor(365.25 * (y + 4716)) + Math.floor(30.6001 * (m + 1)) + d + 2 - a + Math.floor(a / 4) - 1524.5;
}

/** The sun's declination (degrees) and the equation of time (minutes) at
 *  `t`, Julian centuries since J2000.0. */
function sunPosition(t) {
  const L0 = (280.46646 + t * (36000.76983 + 0.0003032 * t)) % 360;  // geometric mean longitude
  const M = 357.52911 + t * (35999.05029 - 0.0001537 * t);            // mean anomaly
  const e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t);       // orbit eccentricity
  const C = Math.sin(rad(M)) * (1.914602 - t * (0.004817 + 0.000014 * t))
    + Math.sin(rad(2 * M)) * (0.019993 - 0.000101 * t) + Math.sin(rad(3 * M)) * 0.000289;
  const omega = 125.04 - 1934.136 * t;
  const lambda = L0 + C - 0.00569 - 0.00478 * Math.sin(rad(omega));  // apparent longitude
  const eps0 = 23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60;
  const eps = eps0 + 0.00256 * Math.cos(rad(omega));                  // corrected obliquity
  const decl = deg(Math.asin(Math.sin(rad(eps)) * Math.sin(rad(lambda))));
  const y = Math.tan(rad(eps / 2)) ** 2;
  const eqTime = 4 * deg(y * Math.sin(2 * rad(L0)) - 2 * e * Math.sin(rad(M))
    + 4 * e * y * Math.sin(rad(M)) * Math.cos(2 * rad(L0))
    - 0.5 * y * y * Math.sin(4 * rad(L0)) - 1.25 * e * e * Math.sin(2 * rad(M)));
  return { decl, eqTime };
}

/** Minutes after 00:00 UTC of the day `jd` starts, for sunrise (rise) or
 *  sunset; NaN when the sun does not cross the horizon. lng is east-positive. */
function eventUTC(rise, jd, lat, lng) {
  const t = (jd - 2451545) / 36525;
  const { decl, eqTime } = sunPosition(t);
  const cosH = Math.cos(rad(90.833)) / (Math.cos(rad(lat)) * Math.cos(rad(decl))) - Math.tan(rad(lat)) * Math.tan(rad(decl));
  if (cosH > 1 || cosH < -1) return { minutes: NaN, cosH };
  const ha = deg(Math.acos(cosH)) * (rise ? 1 : -1);
  return { minutes: 720 - 4 * (lng + ha) - eqTime, cosH };
}

/** { sunrise, sunset } as Date instants for the calendar day `date`
 *  ("YYYY-MM-DD", the day at the place) at lat/lng, or with `polar` set to
 *  'day' (the sun never sets) or 'night' (it never rises) and both null.
 *  Null for an invalid date or point. */
export function sunTimes(date, lat, lng) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date || '');
  if (!m || !Number.isFinite(lat) || !Number.isFinite(lng) || Math.abs(lat) > 90 || Math.abs(lng) > 180) return null;
  const [y, mo, d] = [+m[1], +m[2], +m[3]];
  const jd0 = julianDay(y, mo, d);        // 00:00 UTC on that date
  const base = Date.UTC(y, mo - 1, d);
  const out = { sunrise: null, sunset: null, polar: null };
  for (const rise of [true, false]) {
    // First estimate with the sun's position at the place's local noon
    // (so far east or west the right day is used), then refined with its
    // position at the moment found. Minutes may fall outside 0..1440: far
    // from Greenwich the event is on the previous or next UTC day.
    const first = eventUTC(rise, jd0 + 0.5 - lng / 360, lat, lng);
    if (Number.isNaN(first.minutes)) { out.polar = first.cosH < -1 ? 'day' : 'night'; return out; }
    const again = eventUTC(rise, jd0 + first.minutes / 1440, lat, lng);
    const minutes = Number.isNaN(again.minutes) ? first.minutes : again.minutes;
    out[rise ? 'sunrise' : 'sunset'] = new Date(base + minutes * 60000);
  }
  return out;
}

// -- the place's time zone -----------------------------------------------

// One IANA zone per country (ISO 3166-1 alpha-2) for countries on one clock.
const ZONES = Object.fromEntries((
  'AD:Europe/Andorra AE:Asia/Dubai AF:Asia/Kabul AG:America/Antigua AI:America/Anguilla AL:Europe/Tirane '
  + 'AM:Asia/Yerevan AO:Africa/Luanda AR:America/Argentina/Buenos_Aires AS:Pacific/Pago_Pago AT:Europe/Vienna '
  + 'AW:America/Aruba AX:Europe/Mariehamn AZ:Asia/Baku BA:Europe/Sarajevo BB:America/Barbados BD:Asia/Dhaka '
  + 'BE:Europe/Brussels BF:Africa/Ouagadougou BG:Europe/Sofia BH:Asia/Bahrain BI:Africa/Bujumbura BJ:Africa/Porto-Novo '
  + 'BM:Atlantic/Bermuda BN:Asia/Brunei BO:America/La_Paz BS:America/Nassau BT:Asia/Thimphu BW:Africa/Gaborone '
  + 'BY:Europe/Minsk BZ:America/Belize CF:Africa/Bangui CG:Africa/Brazzaville CH:Europe/Zurich CI:Africa/Abidjan '
  + 'CK:Pacific/Rarotonga CM:Africa/Douala CN:Asia/Shanghai CO:America/Bogota CR:America/Costa_Rica CU:America/Havana '
  + 'CV:Atlantic/Cape_Verde CW:America/Curacao CY:Asia/Nicosia CZ:Europe/Prague DE:Europe/Berlin DJ:Africa/Djibouti '
  + 'DK:Europe/Copenhagen DM:America/Dominica DO:America/Santo_Domingo DZ:Africa/Algiers EE:Europe/Tallinn '
  + 'EG:Africa/Cairo ER:Africa/Asmara ET:Africa/Addis_Ababa FI:Europe/Helsinki FJ:Pacific/Fiji FK:Atlantic/Stanley '
  + 'FO:Atlantic/Faroe FR:Europe/Paris GA:Africa/Libreville GB:Europe/London GD:America/Grenada GE:Asia/Tbilisi '
  + 'GF:America/Cayenne GG:Europe/Guernsey GH:Africa/Accra GI:Europe/Gibraltar GM:Africa/Banjul GN:Africa/Conakry '
  + 'GP:America/Guadeloupe GQ:Africa/Malabo GR:Europe/Athens GT:America/Guatemala GU:Pacific/Guam GW:Africa/Bissau '
  + 'GY:America/Guyana HK:Asia/Hong_Kong HN:America/Tegucigalpa HR:Europe/Zagreb HT:America/Port-au-Prince '
  + 'HU:Europe/Budapest IE:Europe/Dublin IL:Asia/Jerusalem IM:Europe/Isle_of_Man IN:Asia/Kolkata IQ:Asia/Baghdad '
  + 'IR:Asia/Tehran IS:Atlantic/Reykjavik IT:Europe/Rome JE:Europe/Jersey JM:America/Jamaica JO:Asia/Amman '
  + 'JP:Asia/Tokyo KE:Africa/Nairobi KG:Asia/Bishkek KH:Asia/Phnom_Penh KM:Indian/Comoro KN:America/St_Kitts '
  + 'KP:Asia/Pyongyang KR:Asia/Seoul KW:Asia/Kuwait KY:America/Cayman LA:Asia/Vientiane LB:Asia/Beirut '
  + 'LC:America/St_Lucia LI:Europe/Vaduz LK:Asia/Colombo LR:Africa/Monrovia LS:Africa/Maseru LT:Europe/Vilnius '
  + 'LU:Europe/Luxembourg LV:Europe/Riga LY:Africa/Tripoli MA:Africa/Casablanca MC:Europe/Monaco MD:Europe/Chisinau '
  + 'ME:Europe/Podgorica MG:Indian/Antananarivo MK:Europe/Skopje ML:Africa/Bamako MM:Asia/Yangon MO:Asia/Macau '
  + 'MQ:America/Martinique MR:Africa/Nouakchott MT:Europe/Malta MU:Indian/Mauritius MV:Indian/Maldives '
  + 'MW:Africa/Blantyre MY:Asia/Kuala_Lumpur MZ:Africa/Maputo NA:Africa/Windhoek NC:Pacific/Noumea NE:Africa/Niamey '
  + 'NG:Africa/Lagos NI:America/Managua NL:Europe/Amsterdam NO:Europe/Oslo NP:Asia/Kathmandu OM:Asia/Muscat '
  + 'PA:America/Panama PE:America/Lima PG:Pacific/Port_Moresby PH:Asia/Manila PK:Asia/Karachi PL:Europe/Warsaw '
  + 'PR:America/Puerto_Rico PS:Asia/Hebron PY:America/Asuncion QA:Asia/Qatar RE:Indian/Reunion RO:Europe/Bucharest '
  + 'RS:Europe/Belgrade RW:Africa/Kigali SA:Asia/Riyadh SB:Pacific/Guadalcanal SC:Indian/Mahe SD:Africa/Khartoum '
  + 'SE:Europe/Stockholm SG:Asia/Singapore SI:Europe/Ljubljana SK:Europe/Bratislava SL:Africa/Freetown '
  + 'SM:Europe/San_Marino SN:Africa/Dakar SO:Africa/Mogadishu SR:America/Paramaribo SS:Africa/Juba '
  + 'SV:America/El_Salvador SX:America/Lower_Princes SY:Asia/Damascus SZ:Africa/Mbabane TC:America/Grand_Turk '
  + 'TD:Africa/Ndjamena TG:Africa/Lome TH:Asia/Bangkok TJ:Asia/Dushanbe TL:Asia/Dili TM:Asia/Ashgabat TN:Africa/Tunis '
  + 'TO:Pacific/Tongatapu TR:Europe/Istanbul TT:America/Port_of_Spain TW:Asia/Taipei TZ:Africa/Dar_es_Salaam '
  + 'UA:Europe/Kyiv UG:Africa/Kampala UY:America/Montevideo UZ:Asia/Tashkent VA:Europe/Vatican '
  + 'VC:America/St_Vincent VE:America/Caracas VG:America/Tortola VI:America/St_Thomas VN:Asia/Ho_Chi_Minh '
  + 'VU:Pacific/Efate WS:Pacific/Apia YE:Asia/Aden YT:Indian/Mayotte ZA:Africa/Johannesburg ZM:Africa/Lusaka '
  + 'ZW:Africa/Harare'
).split(' ').map((p) => p.split(':')));

// Countries on several clocks: [zone, test(lat, lng)] in order, first match
// wins, the last is the default. Approximate at the borders between zones.
const SPLIT = {
  US: [['Pacific/Honolulu', (la, ln) => ln < -154 && la < 23], ['America/Anchorage', (la, ln) => la > 51 && ln < -129],
    ['America/Phoenix', (la, ln) => la > 31 && la < 37 && ln > -114.8 && ln < -109], ['America/Los_Angeles', (la, ln) => ln < -114.5],
    ['America/Denver', (la, ln) => ln < -101.5], ['America/Chicago', (la, ln) => ln < -86.5], ['America/New_York']],
  CA: [['America/Vancouver', (la, ln) => ln < -120], ['America/Edmonton', (la, ln) => ln < -110],
    ['America/Regina', (la, ln) => ln < -101.5 && la < 60], ['America/Winnipeg', (la, ln) => ln < -89],
    ['America/St_Johns', (la, ln) => ln > -60 && la < 52 && la > 46.5], ['America/Halifax', (la, ln) => ln > -67], ['America/Toronto']],
  MX: [['America/Tijuana', (la, ln) => ln < -112.5 && la > 28], ['America/Mazatlan', (la, ln) => ln < -105.5],
    ['America/Cancun', (la, ln) => ln > -89.2 && la < 22], ['America/Mexico_City']],
  BR: [['America/Rio_Branco', (la, ln) => ln < -66.5], ['America/Manaus', (la, ln) => ln < -56 && la > -18], ['America/Sao_Paulo']],
  AU: [['Australia/Perth', (la, ln) => ln < 129], ['Australia/Darwin', (la, ln) => ln < 138 && la > -26],
    ['Australia/Adelaide', (la, ln) => ln < 141], ['Australia/Brisbane', (la, ln) => la > -28.2],
    ['Australia/Hobart', (la) => la < -39.5], ['Australia/Sydney']],
  RU: [['Europe/Kaliningrad', (la, ln) => ln < 23], ['Europe/Moscow', (la, ln) => ln < 48], ['Europe/Samara', (la, ln) => ln < 55],
    ['Asia/Yekaterinburg', (la, ln) => ln < 69], ['Asia/Omsk', (la, ln) => ln < 77], ['Asia/Novosibirsk', (la, ln) => ln < 88],
    ['Asia/Krasnoyarsk', (la, ln) => ln < 100], ['Asia/Irkutsk', (la, ln) => ln < 113], ['Asia/Yakutsk', (la, ln) => ln < 128],
    ['Asia/Vladivostok', (la, ln) => ln < 142], ['Asia/Magadan', (la, ln) => ln < 160], ['Asia/Kamchatka']],
  ID: [['Asia/Jakarta', (la, ln) => ln < 114.6], ['Asia/Makassar', (la, ln) => ln < 126.5], ['Asia/Jayapura']],
  KZ: [['Asia/Aqtobe', (la, ln) => ln < 66], ['Asia/Almaty']],
  MN: [['Asia/Hovd', (la, ln) => ln < 98], ['Asia/Ulaanbaatar']],
  CD: [['Africa/Kinshasa', (la, ln) => ln < 21], ['Africa/Lubumbashi']],
  ES: [['Atlantic/Canary', (la, ln) => ln < -12], ['Europe/Madrid']],
  PT: [['Atlantic/Azores', (la, ln) => ln < -20], ['Atlantic/Madeira', (la, ln) => ln < -15], ['Europe/Lisbon']],
  EC: [['Pacific/Galapagos', (la, ln) => ln < -85], ['America/Guayaquil']],
  CL: [['Pacific/Easter', (la, ln) => ln < -100], ['America/Santiago']],
  NZ: [['Pacific/Chatham', (la, ln) => ln < -170 || ln > 182], ['Pacific/Auckland']],
  PF: [['Pacific/Marquesas', (la) => la > -11], ['Pacific/Tahiti']],
  KI: [['Pacific/Tarawa', (la, ln) => ln > 0], ['Pacific/Kiritimati', (la, ln) => ln > -160], ['Pacific/Kanton']],
  FM: [['Pacific/Kosrae', (la, ln) => ln > 160], ['Pacific/Chuuk', (la, ln) => ln < 154], ['Pacific/Pohnpei']],
  GL: [['America/Thule', (la, ln) => la > 75 && ln < -55], ['America/Danmarkshavn', (la, ln) => ln > -25 && la > 70], ['America/Nuuk']],
  PS: [['Asia/Gaza', (la, ln) => ln < 34.6], ['Asia/Hebron']],
};

/** The IANA zone for a place, or null when the country code is unknown. */
export function zoneFor(countryCode, lat, lng) {
  const cc = (countryCode || '').toUpperCase();
  const split = SPLIT[cc];
  if (split) {
    for (const [zone, test] of split) if (!test || test(lat, lng)) return zone;
  }
  return ZONES[cc] || null;
}

/** The nautical zone for a longitude: "Etc/GMT+3" is UTC−3 (POSIX signs). */
export function nauticalZone(lng) {
  const n = Math.max(-12, Math.min(12, Math.round(lng / 15))) || 0;
  return { zone: n === 0 ? 'Etc/GMT' : 'Etc/GMT' + (n < 0 ? '+' : '-') + Math.abs(n),
    label: 'UTC' + (n === 0 ? '' : (n < 0 ? '−' : '+') + Math.abs(n)) };
}

/** "HH:MM" of a Date in `zone` (null: the browser's), and the zone's short
 *  name there ("BST", "GMT+10"). */
export function clock(date, zone) {
  const opts = { hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZoneName: 'short' };
  if (zone) opts.timeZone = zone;
  let parts;
  try { parts = new Intl.DateTimeFormat('en-GB', opts).formatToParts(date); } catch (e) {
    delete opts.timeZone;
    parts = new Intl.DateTimeFormat('en-GB', opts).formatToParts(date);
  }
  const get = (type) => (parts.find((p) => p.type === type) || {}).value || '';
  return { time: get('hour') + ':' + get('minute'), zone: get('timeZoneName') };
}

/** What a day's sunrise/sunset note shows: { text, title } or null, for a day `date` and
 *  its first pinned entry `e` (lat, lng, country_code, title). */
export function sunLabel(date, e) {
  if (!e) return null;
  const s = sunTimes(date, e.lat, e.lng);
  if (!s) return null;
  const where = e.title || e.place_name || 'the first pin';
  const known = zoneFor(e.country_code, e.lat, e.lng);
  const nautical = known ? null : nauticalZone(e.lng);
  const zone = known || nautical.zone;
  if (s.polar) {
    return { text: s.polar === 'day' ? '☀ up all day' : '☾ no sunrise',
      title: (s.polar === 'day' ? 'The sun does not set' : 'The sun does not rise') + ' on this day at ' + where };
  }
  const up = clock(s.sunrise, zone);
  const down = clock(s.sunset, zone);
  const zoneNote = known ? 'local time (' + up.zone + ')'
    : nautical.label + ', estimated from the longitude (the pin has no known country, so its time zone is a guess)';
  return { text: '☀ ' + up.time + ' – ' + down.time + (known ? '' : ' ~' + nautical.label),
    title: 'Sunrise ' + up.time + ', sunset ' + down.time + ' at ' + where + ', in ' + zoneNote };
}
