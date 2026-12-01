/*
  PickPal - ESP32 cart node for ECO-TWIN TN (Wokwi)
  Speaks the SAME MQTT contract as node_sim.py:
    publishes  <ROOT>/<CART>/state   {"x":..,"y":..,"soc":..,"epc":"E280..."?}
    subscribes <ROOT>/<CART>/route   {"to_be":["P","R3","R7","P"], ...}
    subscribes <ROOT>/<CART>/cmd     {"alarm":true,"block":true,"reason":"..."}

  Hardware :
    SSD1306 OLED I2C   SDA=21 SCL=22
    Potentiometer      GPIO34   = battery level (0..100 %)
    Button GREEN       GPIO26   = scan the CORRECT RFID tag
    Button RED         GPIO27   = scan a WRONG RFID tag (mispick)
    LED green          GPIO25   (pick OK)
    LED red            GPIO32   (alarm: mispick or SoC rule)
    Buzzer             GPIO33
*/
#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>

// ===================== SETTINGS (edit these) =====================
const char* WIFI_SSID = "wifi-name";
const char* WIFI_PASS = "wifi-password";
const char* BROKER    = "broker.hivemq.com";
const uint16_t PORT   = 1883;
const char* ROOT = "ecotwin-tn-CHANGE-ME";  // MUST equal topic_root in config.user.yaml
const char* CART      = "cart1";
const float SPEED_MPS = 0.6;                     // simulated cart speed
// ==================================================================

#define PIN_SDA       21
#define PIN_SCL       22
#define PIN_POT       34
#define PIN_BTN_OK    26
#define PIN_BTN_BAD   27
#define PIN_LED_OK    25
#define PIN_LED_ALARM 32
#define PIN_BUZ       33

// PoC layout of config.yaml: 3 aisles x 4 faces, aisle gap 1.0 m, face spacing 0.48 m
const int   N_FACES = 12;
const float AISLE_GAP = 1.0, FACE_SP = 0.48;

Adafruit_SSD1306 oled(128, 64, &Wire, -1);
WiFiClient wifi;
PubSubClient mqtt(wifi);
char tState[80], tRoute[80], tCmd[80];

enum Mode { M_IDLE, M_MOVING, M_WAIT_SCAN, M_CHARGING, M_DONE };
Mode mode = M_IDLE;

String targets[24];
int nT = 0, tIdx = 0;
uint16_t pendMask = 0, pickedMask = 0;
float cx = 0, cy = 0, soc = 50;
bool blocked = false, alarmOn = false, firstSoc = true;
unsigned long wrongUntil = 0, okUntil = 0, beepUntil = 0, lastTick = 0, lastAlarmBeep = 0;
bool epcPending = false;
char epcBuf[32];

struct Btn { uint8_t pin; bool last; unsigned long t; };
Btn bOk  = { PIN_BTN_OK,  HIGH, 0 };
Btn bBad = { PIN_BTN_BAD, HIGH, 0 };

// ---------- helpers ----------
int faceNo(const String& s) {
  if (s.length() > 1 && s[0] == 'R') return s.substring(1).toInt();
  return 0;  // "P" or anything else
}

void nodeXY(const String& s, float& x, float& y) {
  int n = faceNo(s);
  if (n <= 0) { x = 0; y = 0; return; }
  int k = (n - 1) / 4, j = (n - 1) % 4;
  x = (k + 1) * AISLE_GAP;
  y = (j + 1) * FACE_SP;
}

float approach(float v, float t, float d) {
  if (fabsf(t - v) <= d) return t;
  return v + (t > v ? d : -d);
}

// Manhattan move: down to the front cross-aisle (y=0), along x, then up the aisle
bool stepTo(float tx, float ty, float d) {
  const float POS_TOL = 0.001;
  if (fabsf(cx - tx) > POS_TOL) {
    if (fabsf(cy) > POS_TOL) { cy = approach(cy, 0, d); return false; }
    cx = approach(cx, tx, d);
    return false;
  }
  cx = tx;
  if (fabsf(cy - ty) > POS_TOL) { cy = approach(cy, ty, d); return false; }
  cy = ty;
  return true;
}

void beep(int freq, int ms) {
  tone(PIN_BUZ, freq);
  beepUntil = millis() + ms;
}

bool wasPressed(Btn& b) {
  bool now = digitalRead(b.pin);
  bool ev = false;
  if (now != b.last && millis() - b.t > 30) {
    b.t = millis();
    b.last = now;
    ev = (now == LOW);
  }
  return ev;
}

// ---------- MQTT in ----------
void handleRoute(const byte* p, unsigned int len) {
  if (blocked) return;  // SoC rule active: ignore new work
  JsonDocument filter;
  filter["to_be"] = true;
  JsonDocument doc;
  if (deserializeJson(doc, (const char*)p, len, DeserializationOption::Filter(filter))) return;
  JsonArray a = doc["to_be"];
  if (a.isNull() || a.size() < 2) return;
  if (mode == M_IDLE || mode == M_DONE) pickedMask = 0;
  nT = 0;
  pendMask = 0;
  for (size_t i = 1; i < a.size() && nT < 24; i++) {  // [0] = start node, skip it
    const char* n = a[i].as<const char*>();
    if (!n) continue;
    targets[nT] = n;
    int f = faceNo(targets[nT]);
    if (f > 0 && f <= N_FACES) pendMask |= (1 << (f - 1));
    nT++;
  }
  tIdx = 0;
  mode = nT ? M_MOVING : M_IDLE;
  Serial.printf("route: %d stops\n", nT);
}

void handleCmd(const byte* p, unsigned int len) {
  JsonDocument doc;
  if (deserializeJson(doc, (const char*)p, len)) return;
  alarmOn = doc["alarm"] | false;
  bool b = doc["block"] | false;
  if (b && !blocked) {  // SoC < 40 %: abandon the job, go to the charger (P)
    blocked = true;
    targets[0] = "P";
    nT = 1;
    tIdx = 0;
    pendMask = 0;
    mode = M_MOVING;
  } else if (!b && blocked) {
    blocked = false;
    if (mode == M_CHARGING) mode = M_IDLE;
  }
  Serial.printf("cmd: alarm=%d block=%d\n", alarmOn, blocked);
}

void onMessage(char* topic, byte* payload, unsigned int len) {
  String t(topic);
  if (t.endsWith("/route")) handleRoute(payload, len);
  else if (t.endsWith("/cmd")) handleCmd(payload, len);
}

// ---------- MQTT out ----------
void publishState() {
  if (!mqtt.connected()) return;
  char b[180];
  int n = snprintf(b, sizeof b, "{\"x\":%.3f,\"y\":%.3f,\"soc\":%.1f", cx, cy, soc);
  if (epcPending) {
    n += snprintf(b + n, sizeof b - n, ",\"epc\":\"%s\"", epcBuf);
    epcPending = false;
  }
  strlcat(b, "}", sizeof b);
  mqtt.publish(tState, b);
}

void ensureMqtt() {
  if (mqtt.connected()) return;
  static unsigned long last = 0;
  if (millis() - last < 3000) return;
  last = millis();
  String id = String("wokwi-") + CART + "-" + String((uint32_t)random(0xFFFF), HEX);
  if (mqtt.connect(id.c_str())) {
    mqtt.subscribe(tRoute);
    mqtt.subscribe(tCmd);
    Serial.println("MQTT connected");
  }
}

// ---------- logic ----------
void arrive() {
  int f = faceNo(targets[tIdx]);
  if (f > 0 && !blocked) {
    mode = M_WAIT_SCAN;  // at a shelf: wait for the RFID scan
    beep(1800, 120);
  } else {  // reached P
    tIdx = nT;
    pendMask = 0;
    mode = blocked ? M_CHARGING : M_DONE;
  }
}

void scan(bool good) {
  if (mode != M_WAIT_SCAN) return;
  int f = faceNo(targets[tIdx]);
  int readFace = good ? f : (f % N_FACES) + 1;  // wrong tag = the neighbouring face
  snprintf(epcBuf, sizeof epcBuf, "E280%020X", (unsigned)readFace);
  epcPending = true;
  publishState();  // twin checks EPC vs the face nearest to (x,y)
  if (readFace == f) {
    pickedMask |= (1 << (f - 1));
    pendMask &= ~(1 << (f - 1));
    okUntil = millis() + 700;
    beep(2400, 100);
    tIdx++;
    mode = (tIdx < nT) ? M_MOVING : M_DONE;
  } else {  // local edge check: wrong shelf, stay and re-scan
    wrongUntil = millis() + 2000;
    beep(300, 450);
  }
}

void tick(float dt) {
  float raw = analogRead(PIN_POT) * 100.0f / 4095.0f;
  soc = firstSoc ? raw : 0.8f * soc + 0.2f * raw;
  firstSoc = false;
  if (soc > 100) soc = 100;
  if (mode == M_MOVING && tIdx < nT && soc > 0.5f) {
    float tx, ty;
    nodeXY(targets[tIdx], tx, ty);
    if (stepTo(tx, ty, SPEED_MPS * dt)) arrive();
  } else if (mode == M_MOVING && tIdx >= nT) {
    mode = M_DONE;
  }
}

void outputs() {
  unsigned long now = millis();
  bool red = alarmOn || (now < wrongUntil && ((now / 150) % 2));
  bool green = (now < okUntil) || (mode == M_WAIT_SCAN && ((now / 500) % 2));
  digitalWrite(PIN_LED_ALARM, red);
  digitalWrite(PIN_LED_OK, green);
  if (alarmOn && now - lastAlarmBeep > 1200) { lastAlarmBeep = now; beep(1000, 150); }
  if (beepUntil && now > beepUntil) { noTone(PIN_BUZ); beepUntil = 0; }
}

// ---------- OLED ----------
const char* statusText() {
  if (millis() < wrongUntil) return "WRONG!";
  switch (mode) {
    case M_IDLE: return "NO ORDER";
    case M_MOVING: return blocked ? "TO CHARGER" : "DRIVING";
    case M_WAIT_SCAN: return "SCAN TAG";
    case M_CHARGING: return "CHARGE";
    case M_DONE: return "DONE!";
  }
  return "";
}

void drawUI() {
  bool blink = (millis() / 400) % 2;
  int cur = (tIdx < nT && mode != M_DONE) ? faceNo(targets[tIdx]) : 0;
  oled.clearDisplay();
  oled.setTextColor(SSD1306_WHITE);
  oled.setTextSize(1);

  // top bar
  oled.setCursor(0, 0);
  oled.print(CART);
  oled.setCursor(40, 0);
  oled.print(mqtt.connected() ? "MQTT" : "----");
  if (blocked) { oled.setCursor(82, 0); oled.print("!"); }
  oled.drawRect(94, 0, 30, 9, SSD1306_WHITE);
  oled.fillRect(124, 2, 2, 5, SSD1306_WHITE);
  oled.fillRect(95, 1, (int)(28 * soc / 100.0f), 7, SSD1306_WHITE);

  // coordinates
  char buf[24];
  snprintf(buf, sizeof buf, "x%.2f y%.2f", cx, cy);
  oled.setCursor(0, 12);
  oled.print(buf);

  // mini warehouse map (aisles dotted, faces as squares)
  for (int k = 0; k < 3; k++) {
    int px = 6 + (k + 1) * 16;
    for (int y = 26; y <= 58; y += 4) oled.drawPixel(px, y, SSD1306_WHITE);
  }
  for (int x = 6; x <= 54; x += 4) oled.drawPixel(x, 58, SSD1306_WHITE);
  oled.drawRect(1, 53, 10, 10, SSD1306_WHITE);  // packing / charging station P
  for (int f = 1; f <= N_FACES; f++) {
    int k = (f - 1) / 4, j = (f - 1) % 4;
    int px = 6 + (k + 1) * 16;
    int py = 58 - (int)((j + 1) * FACE_SP * 16 + 0.5f);
    bool picked = pickedMask & (1 << (f - 1));
    bool pend = pendMask & (1 << (f - 1));
    if (picked) oled.fillRect(px - 2, py - 2, 5, 5, SSD1306_WHITE);
    else if (f == cur) { if (blink) oled.fillRect(px - 2, py - 2, 5, 5, SSD1306_WHITE); else oled.drawRect(px - 2, py - 2, 5, 5, SSD1306_WHITE); }
    else if (pend) oled.drawRect(px - 2, py - 2, 5, 5, SSD1306_WHITE);
    else oled.drawPixel(px, py, SSD1306_WHITE);
  }
  int cpx = 6 + (int)(cx * 16 + 0.5f);
  int cpy = 58 - (int)(cy * 16 + 0.5f);
  oled.fillCircle(cpx, cpy, 2, SSD1306_WHITE);
  oled.drawCircle(cpx, cpy, 4, SSD1306_WHITE);

  // right panel
  oled.setCursor(70, 14);
  oled.print("NEXT");
  oled.setTextSize(2);
  oled.setCursor(70, 24);
  if (cur > 0) { oled.print("R"); oled.print(cur); }
  else oled.print(nT && mode != M_DONE ? "P" : "--");
  oled.setTextSize(1);
  snprintf(buf, sizeof buf, "SoC %d%%", (int)soc);
  oled.setCursor(70, 42);
  oled.print(buf);
  oled.setCursor(70, 53);
  oled.print(statusText());
  oled.display();
}

// ---------- setup / loop ----------
void setup() {
  Serial.begin(115200);
  pinMode(PIN_BTN_OK, INPUT_PULLUP);
  pinMode(PIN_BTN_BAD, INPUT_PULLUP);
  pinMode(PIN_LED_OK, OUTPUT);
  pinMode(PIN_LED_ALARM, OUTPUT);
  pinMode(PIN_BUZ, OUTPUT);
  Wire.begin(PIN_SDA, PIN_SCL);
  Wire.setClock(400000);
  oled.begin(SSD1306_SWITCHCAPVCC, 0x3C);
  oled.clearDisplay();
  oled.setTextColor(SSD1306_WHITE);
  oled.setTextSize(1);
  oled.setCursor(0, 0);
  oled.println("ECO-TWIN TN");
  oled.println("PickPal cart node");
  oled.println();
  oled.println("WiFi...");
  oled.display();

  WiFi.begin(WIFI_SSID, WIFI_PASS);
  while (WiFi.status() != WL_CONNECTED) { delay(250); Serial.print("."); }
  Serial.println("\nWiFi OK");

  snprintf(tState, sizeof tState, "%s/%s/state", ROOT, CART);
  snprintf(tRoute, sizeof tRoute, "%s/%s/route", ROOT, CART);
  snprintf(tCmd,   sizeof tCmd,   "%s/%s/cmd",   ROOT, CART);
  mqtt.setServer(BROKER, PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(8192);
  beep(2000, 80);
}

void loop() {
  ensureMqtt();
  mqtt.loop();
  if (wasPressed(bOk))  scan(true);
  if (wasPressed(bBad)) scan(false);
  if (millis() - lastTick >= 200) {  // 5 Hz like the real node
    lastTick = millis();
    tick(0.2f);
    publishState();
    drawUI();
  }
  outputs();
}