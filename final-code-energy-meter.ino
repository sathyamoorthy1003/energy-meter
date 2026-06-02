#include <SPI.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SH110X.h>
#include <ZMPT101B.h>
#include <EEPROM.h>

#define VOLTAGE_PIN      A0
#define CT_PIN           A2
#define BUZZER_PIN       8
#define BUTTON_PIN       2

// ==============================
//  OLED 1.3" CONFIGURATION
// ==============================
#define SCREEN_WIDTH 128
#define SCREEN_HEIGHT 64
#define OLED_RESET     -1
Adafruit_SH1106G display = Adafruit_SH1106G(SCREEN_WIDTH, SCREEN_HEIGHT, &Wire, OLED_RESET);

// ==============================
//  EEPROM ENERGY PERSISTENCE
// ==============================
#define EEPROM_ADDR_ENERGY   0
#define EEPROM_ADDR_MAGIC    4
#define EEPROM_MAGIC_VALUE   0xA5
#define EEPROM_SAVE_INTERVAL 10000UL   // Save every 10 seconds (was 30s)
#define EEPROM_SAVE_DELTA    0.000010f

float lastSavedEnergy = 0.0f;
unsigned long lastEEPROMSave = 0;

float eepromReadFloat(int addr) {
  float val;
  EEPROM.get(addr, val);
  return val;
}

void eepromWriteFloat(int addr, float val) {
  EEPROM.put(addr, val);
}

// ==============================
//  CALIBRATION & SAMPLING
// ==============================
#define VOLTAGE_SENS    500.0f
#define CT_SCALE        3.3f
const unsigned long SAMPLE_WINDOW_US = 200000UL;
const float ADC_TO_V = 5.0 / 1023.0;
#define PP_NOISE_MV     10.0f          // Lowered from 15.0 to catch light loads

// ==============================
//  ENERGY THRESHOLDS
// ==============================
const float THRESHOLD_1 = 0.000400f;
const float THRESHOLD_2 = 0.000700f;
const float THRESHOLD_3 = 0.000900f;
const float FINAL_LIMIT = 0.001000f;

// Trigger flags
bool triggered1          = false;
bool triggered2          = false;
bool triggered3          = false;
bool finalLimitTriggered = false;

int currentPage = 0;
bool lastButtonState = HIGH;
unsigned long lastDebounceTime = 0;
const unsigned long debounceDelay = 50;

// ==============================
//  STATE & TIMING
// ==============================
unsigned long lastTime   = 0;
float         energy_kWh = 0.0;
ZMPT101B      voltageSensor(VOLTAGE_PIN);

const int frequency    = 3000;
bool buzzerActive      = false;
bool buzzerIsOnState   = false;
unsigned long lastAlarmToggle  = 0;
unsigned long warningStartTime = 0;

bool showWarningOnOLED             = false;
unsigned long warningOLEDStartTime = 0;
const char* currentOLEDMessage     = "";
float currentOLEDWarningValue      = 0.0f;

unsigned long lastPrintTime = 0;
const unsigned long printInterval = 2000;

// ══════════════════════════════════════════════════
//  measureCurrent()
// ══════════════════════════════════════════════════
float measureCurrent(float *ppMv_out) {
  double        sum   = 0.0;
  double        sumSq = 0.0;
  unsigned long count = 0;
  float         vMin  = 5.0, vMax = 0.0;

  analogRead(CT_PIN); // Discard first read
  unsigned long t0 = micros();
  while (micros() - t0 < SAMPLE_WINDOW_US) {
    float v = analogRead(CT_PIN) * ADC_TO_V;
    sum   += v;
    sumSq += (double)v * v;
    if (v < vMin) vMin = v;
    if (v > vMax) vMax = v;
    count++;
  }
  if (ppMv_out) *ppMv_out = (vMax - vMin) * 1000.0f;
  if (count < 2) return 0.0f;

  double mean     = sum / count;
  double variance = (sumSq / count) - (mean * mean);
  if (variance < 0.0) variance = 0.0;

  return sqrt((float)variance) * CT_SCALE;
}

// ══════════════════════════════════════════════════
//  OLED DRAW ENGINE
// ══════════════════════════════════════════════════
void updateOLEDDisplay(float v, float i, float p, float e) {
  display.clearDisplay();
  display.setTextColor(SH110X_WHITE);

  // ── Warning Popup Override ────────────────────────
  if (showWarningOnOLED) {
    display.setTextSize(1);
    display.setCursor(0, 4);
    display.print(F("*** "));
    display.print(currentOLEDMessage);
    display.println(F(" ***"));

    display.drawFastHLine(0, 16, 128, SH110X_WHITE);

    display.setCursor(0, 24);
    display.setTextSize(2);
    display.print(currentOLEDWarningValue, 6);

    display.setTextSize(1);
    display.setCursor(0, 48);
    display.println(F("units used."));
    display.display();
    return;
  }

  // ── Normal Pages ──────────────────────────────────
  switch (currentPage) {

    case 0: // Live Data
      display.setTextSize(1);
      display.setCursor(30, 0);
      display.println(F("LIVE DATA"));

      display.setCursor(0, 16);
      display.print(F("V: "));
      display.print(v, 1);
      display.print(F("V"));

      display.setCursor(70, 16);
      display.print(F("I: "));
      display.print(i, 3);
      display.print(F("A"));

      display.setCursor(0, 32);
      display.print(F("P: "));
      display.print(p, 1);
      display.print(F("W"));

      display.setCursor(0, 48);
      display.print(F("E: "));
      display.print(e, 6);
      display.print(F("kWh"));
      break;

    case 1: // Yesterday
      display.setTextSize(1);
      display.setCursor(20, 0);
      display.println(F("YESTERDAY"));

      display.setCursor(0, 20);
      display.println(F("Energy: 3.42 kWh"));

      display.setCursor(0, 35);
      display.println(F("Peak: 421 W"));
      break;

    case 2: // Weekly
      display.setTextSize(1);
      display.setCursor(30, 0);
      display.println(F("WEEKLY"));

      display.setCursor(0, 18);
      display.println(F("Total:   0.00 kWh"));

      display.setCursor(0, 34);
      display.println(F("Avg/day: 0.00 kWh"));

      display.setCursor(0, 50);
      display.println(F("Peak:    0 W"));
      break;
  }

  display.display();
}

// ══════════════════════════════════════════════════
//  SETUP
// ══════════════════════════════════════════════════
void setup() {
  Serial.begin(9600);
  while (!Serial) { ; }

  pinMode(BUZZER_PIN, OUTPUT);
  pinMode(BUTTON_PIN, INPUT_PULLUP);

  voltageSensor.setSensitivity(VOLTAGE_SENS);

  delay(500);
  if (!display.begin(0x3C, true)) {
    Serial.println(F("SH1106 allocation failed"));
    for (;;);
  }
  display.clearDisplay();
  display.display();

  // ── EEPROM: Restore saved energy ─────────────────
  if (EEPROM.read(EEPROM_ADDR_MAGIC) == EEPROM_MAGIC_VALUE) {
    energy_kWh = eepromReadFloat(EEPROM_ADDR_ENERGY);

    // Guard against corrupted/NaN values
    if (isnan(energy_kWh) || energy_kWh < 0.0f || energy_kWh > 99999.0f) {
      energy_kWh = 0.0f;
    }

    Serial.print(F("EEPROM restored energy: "));
    Serial.print(energy_kWh, 6);
    Serial.println(F(" kWh"));
  } else {
    // First ever run
    EEPROM.write(EEPROM_ADDR_MAGIC, EEPROM_MAGIC_VALUE);
    eepromWriteFloat(EEPROM_ADDR_ENERGY, 0.0f);
    energy_kWh = 0.0f;
    Serial.println(F("First run — EEPROM initialized."));
  }

  // Pre-arm flags so already-passed thresholds don't re-trigger on boot
  if (energy_kWh >= THRESHOLD_1) triggered1 = true;
  if (energy_kWh >= THRESHOLD_2) triggered2 = true;
  if (energy_kWh >= THRESHOLD_3) triggered3 = true;
  if (energy_kWh >= FINAL_LIMIT) finalLimitTriggered = true;

  lastSavedEnergy = energy_kWh;
  // ─────────────────────────────────────────────────

  Serial.println(F("\n================================================"));
  Serial.println(F("    ENERGY METER: TIMED OLED & AUDIO SYSTEMS"));
  Serial.println(F("================================================"));

  delay(2000);
  lastTime       = millis();
  lastPrintTime  = millis();
  lastEEPROMSave = millis();
}

// ══════════════════════════════════════════════════
//  LOOP
// ══════════════════════════════════════════════════
void loop() {
  unsigned long now = millis();

  // ── 1. SENSING & ENERGY ACCUMULATION ─────────────
  float Vrms = voltageSensor.getRmsVoltage();
  float ppMv = 0.0;
  float Irms = measureCurrent(&ppMv);
  if (ppMv < PP_NOISE_MV) Irms = 0.0;

  float power = Vrms * Irms;
  float hours = (now - lastTime) / 3600000.0f;
  if (power > 0.0) {
    energy_kWh += (power / 1000.0f) * hours;
  }
  lastTime = now;

  // ── 2. EEPROM PERIODIC SAVE ───────────────────────
  if (now - lastEEPROMSave >= EEPROM_SAVE_INTERVAL) {
    lastEEPROMSave = now;
    if (energy_kWh - lastSavedEnergy >= EEPROM_SAVE_DELTA) {
      eepromWriteFloat(EEPROM_ADDR_ENERGY, energy_kWh);
      lastSavedEnergy = energy_kWh;
      Serial.print(F("[EEPROM] Saved: "));
      Serial.print(energy_kWh, 6);
      Serial.println(F(" kWh"));
    }
  }

  // ── 3. THRESHOLD DETECTION — FIXED ───────────────

  // 1st Warning
  if (!triggered1 && energy_kWh >= THRESHOLD_1) {
    triggered1 = true;
    eepromWriteFloat(EEPROM_ADDR_ENERGY, energy_kWh); // Immediate save
    lastSavedEnergy = energy_kWh;
    buzzerActive = true;
    warningStartTime = now;
    showWarningOnOLED = true;
    warningOLEDStartTime = now;
    currentOLEDMessage = "1st Warning";
    currentOLEDWarningValue = THRESHOLD_1;
    Serial.println(F("\n>>> [ALERT] 1st Warning Crossed! Beeping for 3 seconds."));
  }

  // 2nd Warning
  if (!triggered2 && energy_kWh >= THRESHOLD_2) {
    triggered2 = true;
    eepromWriteFloat(EEPROM_ADDR_ENERGY, energy_kWh); // Immediate save
    lastSavedEnergy = energy_kWh;
    buzzerActive = true;
    warningStartTime = now;
    showWarningOnOLED = true;
    warningOLEDStartTime = now;
    currentOLEDMessage = "2nd Warning";
    currentOLEDWarningValue = THRESHOLD_2;
    Serial.println(F("\n>>> [ALERT] 2nd Warning Crossed! Beeping for 3 seconds."));
  }

  // 3rd Warning
  if (!triggered3 && energy_kWh >= THRESHOLD_3) {
    triggered3 = true;
    eepromWriteFloat(EEPROM_ADDR_ENERGY, energy_kWh); // Immediate save
    lastSavedEnergy = energy_kWh;
    buzzerActive = true;
    warningStartTime = now;
    showWarningOnOLED = true;
    warningOLEDStartTime = now;
    currentOLEDMessage = "3rd Warning";
    currentOLEDWarningValue = THRESHOLD_3;
    Serial.println(F("\n>>> [ALERT] 3rd Warning Crossed! Beeping for 3 seconds."));
  }

  // Final Limit
  if (!finalLimitTriggered && energy_kWh >= FINAL_LIMIT) {
    finalLimitTriggered = true;
    eepromWriteFloat(EEPROM_ADDR_ENERGY, energy_kWh); // Immediate save
    lastSavedEnergy = energy_kWh;
    buzzerActive = true;
    warningStartTime = now;
    showWarningOnOLED = true;
    warningOLEDStartTime = now;
    currentOLEDMessage = "FINAL LIMIT";
    currentOLEDWarningValue = FINAL_LIMIT;
    Serial.println(F("\n╔═════════════════════════════════════════════╗"));
    Serial.println(F("║ !!! CRITICAL ENERGY LIMIT REACHED !!!       ║"));
    Serial.println(F("╚═════════════════════════════════════════════╝"));
  }

  // ── 4. AUDIO TIMEOUT ──────────────────────────────
  unsigned long alarmDuration = finalLimitTriggered ? 10000 : 3000;
  if (buzzerActive) {
    if (now - warningStartTime >= alarmDuration) {
      buzzerActive = false;
      noTone(BUZZER_PIN);
    }
  }

  // ── 5. OLED WARNING POPUP TIMEOUT ────────────────
  if (showWarningOnOLED) {
    if (now - warningOLEDStartTime >= 5000) {
      showWarningOnOLED = false;
      updateOLEDDisplay(Vrms, Irms, power, energy_kWh);
    }
  }

  // ── 6. PAGE SWITCH BUTTON ─────────────────────────
  bool reading = digitalRead(BUTTON_PIN);
  if (reading != lastButtonState) lastDebounceTime = now;

  if ((now - lastDebounceTime) > debounceDelay) {
    static bool buttonPressed = false;
    if (reading == LOW && !buttonPressed) {
      currentPage++;
      if (currentPage > 2) currentPage = 0;
      buttonPressed = true;
    }
    if (reading == HIGH) buttonPressed = false;
  }
  lastButtonState = reading;

  // ── 7. AUDIO WAVE OSCILLATOR ──────────────────────
  if (buzzerActive) {
    if (now - lastAlarmToggle >= 150) {
      lastAlarmToggle = now;
      buzzerIsOnState = !buzzerIsOnState;
      if (buzzerIsOnState) tone(BUZZER_PIN, frequency);
      else                 noTone(BUZZER_PIN);
    }
  } else {
    noTone(BUZZER_PIN);
  }

  // ── 8. OLED REGULAR REFRESH ───────────────────────
  static unsigned long lastOLEDRefresh = 0;
  if (now - lastOLEDRefresh >= 300) {
    lastOLEDRefresh = now;
    updateOLEDDisplay(Vrms, Irms, power, energy_kWh);
  }

  // ── 9. PERIODIC SERIAL PRINT ─────────────────────
  if (now - lastPrintTime >= printInterval) {
    lastPrintTime = now;
    Serial.print(F("  "));
    Serial.print(Vrms, 1);       Serial.print(F(" V\t| "));
    Serial.print(Irms, 4);       Serial.print(F(" A\t| "));
    Serial.print(power, 2);      Serial.print(F(" W\t| "));
    Serial.print(energy_kWh, 6); Serial.print(F(" kWh\t| Status: "));

    if (finalLimitTriggered) Serial.println(buzzerActive ? F("CRITICAL ALARM!!") : F("SILENCED"));
    else if (buzzerActive)   Serial.println(F("WARNING ACTIVE"));
    else                     Serial.println(F("Normal"));
  }
}
