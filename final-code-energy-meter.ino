#include <ZMPT101B.h>

// -------- VOLTAGE SENSOR --------
#define SENSITIVITY 500.0f
ZMPT101B voltageSensor(A0, 50.0);

// -------- CURRENT SENSOR --------
const int currentPin = A1;
float sensitivity = 0.185;   // 5A sensor

// -------- VARIABLES --------
unsigned long lastTime = 0;
float energy_kWh = 0;

// dynamic offset
float zeroOffset = 2.5;

void setup() {
  Serial.begin(9600);
  voltageSensor.setSensitivity(SENSITIVITY);

  // initial estimate
  float sum = 0;
  for (int i = 0; i < 500; i++) {
    sum += analogRead(currentPin) * (5.0 / 1023.0);
    delay(1);
  }
  zeroOffset = sum / 500;

  Serial.println("=== ENERGY METER (AUTO ZERO) ===");
  lastTime = millis();
}

void loop() {

  unsigned long now = millis();

  // -------- VOLTAGE --------
  float Vrms = voltageSensor.getRmsVoltage();

  // -------- CURRENT RMS --------
  float sum = 0;
  int samples = 1000;

  for (int i = 0; i < samples; i++) {
    float v = analogRead(currentPin) * (5.0 / 1023.0);

    // update offset slowly (adaptive)
    zeroOffset = 0.999 * zeroOffset + 0.001 * v;

    float current = (v - zeroOffset) / sensitivity;
    sum += current * current;
  }

  float Irms = sqrt(sum / samples);

  // -------- NOISE CUT --------
  if (Irms < 0.02) Irms = 0;   // slightly higher cutoff

  // -------- POWER --------
  float power = Vrms * Irms;
  if (power < 2) power = 0;

  // -------- ENERGY --------
  float timeHours = (now - lastTime) / 3600000.0;
  if (power > 0) {
    energy_kWh += (power * timeHours) / 1000.0;
  }
  lastTime = now;

  // -------- OUTPUT --------
  Serial.print("Voltage: ");
  Serial.print(Vrms, 2);
  Serial.print(" V | Current: ");
  Serial.print(Irms, 4);
  Serial.print(" A | Power: ");
  Serial.print(power, 2);
  Serial.print(" W | Units: ");
  Serial.print(energy_kWh, 6);
  Serial.println(" kWh");

  delay(2000);
}