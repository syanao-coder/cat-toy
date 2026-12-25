// cat-toy ESP32-S3 ファームウェア
//
// 役割は「目」と「手」だけ。猫の認識や遊び方の判断は NAS 側（cattoy run）が行う。
//   映像   :81/stream   MJPEG（NAS が猫を探している間だけ接続される）
//          :80/capture  静止画 1 枚（猫がいない間はこちらを 1 秒ごとに取りに来る）
//   状態   :80/status   JSON（電波強度・ボタンが押された回数など）
//   指令   UDP :4210    "CT1 <key> <seq> <パンのパルス幅us> <チルトのパルス幅us> <サーボ有効0/1> <レーザー0/1>"
//
// 遠隔メンテナンス（設置後に取り外さずに済むように）
//   :80/update  POST   新しいファームウェア（.bin）を書き込んで再起動する（ヘッダー X-Cattoy-Key が必要）
//   :80/reboot  POST   再起動する
//   :80/wifi    POST   Wi-Fi の SSID・パスワードを変えて再起動する（ssid=...&pass=...）
//   :80/motion  POST   サーボの動かし方を変えて保存する（speed=<us/秒>&accel=<us/秒^2>。小さいほど静かでゆっくり）
//   :80/camera  POST   カメラの暗い所での動かし方を変えて保存する（gain=<感度の上限>&night=<露光を延ばす段階>&quality=<画質>）
//   ArduinoOTA         Arduino IDE の「ネットワークポート」から直接書き込むこともできる
//   新しいファームウェアが起動に失敗したら（1 分以内にネットワークにつながらない・3 回起動しても確定できない）、自動で前の版に戻る。
//   Wi-Fi に 3 分つながらなければ、設定用のアクセスポイント「cattoy-setup」を出す。
//   カメラが動かなくても（ケーブルのゆるみなど）ネットワークにはつなぐ。状態の確認と書き換えができ、10 分ごとに再起動して試し直す。
//
// 有線 LAN: W5500 を挿してあり、LAN ケーブルで IP アドレスがもらえたら有線を使い、Wi-Fi は切る（電力を抑える）。
//           W5500 がない・ケーブルが抜けている・IP がもらえないときは、今までどおり Wi-Fi を使う。
//
// 安全装置: 指令が 0.3 秒届かなければレーザーを消し、3 秒届かなければサーボを止める。
//           サーボが狙いの近く（4° 以内）に来るまでは、点灯の指示があっても点けない（移動の途中を照らさない）。
//           Wi-Fi が切れても NAS のプログラムが止まっても、書き換え中も、レーザーが点いたままにはならない。
//
// サーボ: 指示された角度へ、速さと加速度を抑えて近づける（servo_motion.h）。電流の山と音を抑えるため。
//         動かし始めるときは、2 つのサーボの動き出しをずらす。
// 暗い部屋: カメラ（OV2640）は、部品の初期設定のままだと感度が 2 倍で頭打ちになり、暗い部屋が黒くつぶれる。
//         上限を CAM_GAIN 倍まで上げ、それでも足りないときだけ露光を延ばす（1 秒あたりの枚数は減る）。明るくなれば戻す。
// 再起動の記録: 前回の再起動の理由（電圧の低下・電源の瞬断・暴走など）と、直前にサーボが動いていたかを /status に出す。
//
// 対象ボード: ESP32-S3-WROOM-1 N16R8 のカメラ付きボード（Freenove ESP32-S3-WROOM CAM 互換の配置）
// 必要なもの: Arduino IDE ＋ esp32 ボードパッケージ 3.x（書き込み方法は firmware/README.md）

#include <ArduinoOTA.h>
#include <ETH.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <Update.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <lwip/sockets.h>

#include "driver/ledc.h"
#include "esp_camera.h"
#include "esp_core_dump.h"
#include "esp_flash.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_partition.h"
#include "servo_motion.h"
#include "secrets.h"  // secrets.example.h をコピーして作る（Wi-Fi の SSID・パスワードなど）

#define FW_VERSION "0.6.1"

// NAS が書き込む前に「このリポジトリのファームウェアか」「版とビルド日時」を確かめるための目印。消さないこと。
// （目印のないファームウェアには遠隔更新や自動の巻き戻しが入っておらず、書き込むと設置したまま戻せなくなるため）
extern "C" const char CATTOY_FW_TAG[] = "CATTOY_FW|" FW_VERSION "|" __DATE__ " " __TIME__ "|";

// ---------------------------------------------------------------- カメラのピン（ESP32-S3-EYE と同じ配置）
#define PWDN_GPIO_NUM -1
#define RESET_GPIO_NUM -1
#define XCLK_GPIO_NUM 15
#define SIOD_GPIO_NUM 4
#define SIOC_GPIO_NUM 5
#define Y9_GPIO_NUM 16
#define Y8_GPIO_NUM 17
#define Y7_GPIO_NUM 18
#define Y6_GPIO_NUM 12
#define Y5_GPIO_NUM 10
#define Y4_GPIO_NUM 8
#define Y3_GPIO_NUM 9
#define Y2_GPIO_NUM 11
#define VSYNC_GPIO_NUM 6
#define HREF_GPIO_NUM 7
#define PCLK_GPIO_NUM 13

// ---------------------------------------------------------------- サーボ・レーザー・ボタン
#define PAN_PIN 14
#define TILT_PIN 21
#define LASER_PIN 47
#define BUTTON_PIN 0   // 基板の BOOT ボタン（起動後は普通のボタンとして使える）
#define RGB_LED_PIN 48 // 基板のフルカラー LED（状態表示）

// 有線 LAN（W5500）。docs/hardware.md の「有線 LAN 用の口」・docs/pcb.md の接続表と同じ。ほかの用途に使わないこと。
// IO2 はボード上の LED につながっているので、ESP32 が出力する SCK に使う（W5500 が出力する MISO には使わない）。
// 通信中はその LED がかすかに光る。W5500 の RST は基板の抵抗で 3.3V に固定（ESP32 からは動かさない）
#define ETH_SCK_PIN 2
#define ETH_MOSI_PIN 42
#define ETH_MISO_PIN 41
#define ETH_CS_PIN 1
#define ETH_INT_PIN 3
#define ETH_RST_PIN -1
#define ETH_SPI_MHZ 20

// GPIO35〜37 は N16R8 では PSRAM が使っているので使わないこと。
// GPIO38〜40 はボードの microSD、19・20 と 43・44 は USB-C、45・46 は起動モードを決めるピン

#define SERVO_FREQ_HZ 50
#define SERVO_RES_BITS 14
#define PAN_LEDC_CH 4  // カメラのクロックが LEDC チャンネル 0（タイマー 0）を使うので、別のチャンネル・タイマーにする
#define TILT_LEDC_CH 5
// サーボはパルスを受けた直後に大きな電流を使う。2 つのパルスが同時に始まると電流の山が重なって電圧が下がるので、
// チルトのパルスを半周期（10 ms）遅らせる
#define TILT_PHASE (1 << (SERVO_RES_BITS - 1))
#define PULSE_MIN_US 500
#define PULSE_MAX_US 2500

#define SERVO_STEP_MS 20          // サーボのパルスは 20 ms ごとなので、途中の角度もこの間隔で進める
#define SERVO_SPEED_US 4000       // 最高の速さ（us/秒）。4000 = 毎秒 360°
#define SERVO_ACCEL_US 60000      // 加速度（us/秒^2）
#define SERVO_SPEED_MIN 300
#define SERVO_SPEED_MAX 20000
#define SERVO_ACCEL_MIN 3000
#define SERVO_ACCEL_MAX 1000000
#define SERVO_STAGGER_MS 250      // パルスを出し始めるとき、パンからチルトまでの間（動き出しの電流を重ねない）
#define SERVO_SETTLE_MS 700       // パルスを出し始めてからこの間は、向きが定まらないのでレーザーを点けない
#define LASER_AIM_US 45           // 狙いからこれ以上（45us = 4°）離れている間は、レーザーを点けない（移動の途中を照らさない）

// 暗い部屋でのカメラの設定（:80/camera で変えて保存できる）
#define CAM_GAIN 32               // 感度の上限（2・4・8・16・32・64・128 倍）。上げるほど明るく、ざらつきも増える
#define CAM_NIGHT 1               // 感度を上限まで上げても足りないとき、露光を延ばす段階（0 = 延ばさない、1 = 2 倍まで、2 = 4 倍まで）
#define CAM_QUALITY 12            // JPEG の画質（小さいほどきれいで重い）
#define CAM_NOISY_QUALITY 20      // 感度が 8 倍以上のときの画質。ざらつきで 1 枚が大きくなり、届くのが遅れるため
#define CAM_FRAME_LINES 672       // 1 枚の行数。この行数を足すごとに、露光できる時間が 1 枚分延びる
#define CAM_DARK_LEVEL 40         // 画面の平均の明るさがこれより暗ければ、露光を延ばす
#define CAM_CHECK_MS 500          // 明るさを確かめる間隔

#define UDP_PORT 4210
#define LASER_TIMEOUT_MS 300
#define SERVO_TIMEOUT_MS 3000

#define ETH_TIMEOUT_MS (20UL * 1000)              // W5500 があるとき、有線で IP がもらえるまで待つ時間（過ぎたら Wi-Fi へ）
#define ETH_LINK_TIMEOUT_MS (5UL * 1000)          // ケーブルの接続（リンク）がこれだけ来なければ、ケーブルなしとみなす
#define ETH_LOST_RESTART_MS (60UL * 1000)        // 有線でつないだ後、LAN がこれだけ切れたままなら再起動する
#define WIFI_TIMEOUT_MS (3UL * 60 * 1000)          // これだけつながらなければ設定用アクセスポイントを出す
#define WIFI_TIMEOUT_NEW_FW_MS (60UL * 1000)       // 書き換え直後の初回起動でこれだけつながらなければ前の版に戻す
#define SETUP_AP_SSID "cattoy-setup"
#define SETUP_AP_TIMEOUT_MS (10UL * 60 * 1000)     // 設定されなければ再起動して、もう一度つなぎに行く
#define CAMERA_TRIES 3                             // 起動のとき、カメラの初期化を試す回数
#define CAMERA_RETRY_MS (10UL * 60 * 1000)         // カメラなしで動いているとき、再起動して試し直すまでの時間
#define CAMERA_FAIL_LIMIT 5                        // 動いていたカメラが続けてこれだけ失敗したら、再起動して直す（1 回の失敗に約 4 秒かかる）

#ifndef CATTOY_KEY
#define CATTOY_KEY ""
#endif
#ifndef CATTOY_HOSTNAME
#define CATTOY_HOSTNAME "cattoy"
#endif

// ---------------------------------------------------------------- 状態
static WiFiUDP udp;
static httpd_handle_t ctrlHttpd = NULL;
static httpd_handle_t streamHttpd = NULL;

static volatile bool laserOn = false;
static volatile bool laserWanted = false;  // NAS からの点灯の指示（実際に点けるかは applyLaser() が決める）
static volatile bool servoOn = false;
static ServoAxis panAxis, tiltAxis;           // 今のパルス幅と目標
static bool panAttached = false, tiltAttached = false;
static unsigned long servoOnAt = 0;
static float servoSpeed = SERVO_SPEED_US, servoAccel = SERVO_ACCEL_US;
static volatile int cameraFails = 0;          // カメラが続けて失敗した回数
static volatile unsigned long lastCmdMs = 0;
static volatile unsigned long lastSeq = 0;
static volatile unsigned long cmdCount = 0;
static volatile unsigned long buttonCount = 0;
static volatile int streamClients = 0;
static volatile bool updating = false;       // 書き換え中は指令を受け付けない
static volatile unsigned long rebootAt = 0;  // 0 以外ならこの時刻に再起動する
static bool setupMode = false;               // 設定用アクセスポイントを出している
static bool newFirmware = false;             // 書き換え直後の試運転中（Wi-Fi につながるまで仮の状態）
static bool idfPendingVerify = false;        // ブートローダーの自動ロールバックが有効な環境での「確認待ち」状態
static bool wired = false;                   // 有線 LAN（W5500）でつながっている
static bool cameraOk = false;                // 起動のとき、カメラの初期化ができた
static int camGainMax = CAM_GAIN, camNightMax = CAM_NIGHT, camQuality = CAM_QUALITY;
static volatile bool camChanged = true;      // 設定をカメラに書き直す
static volatile int camGain = 0, camNight = 0, camLevel = 0;  // 今の感度（倍）、露光を延ばしている段階、画面の明るさ（0〜255）
static Preferences prefs;
static String wifiSsid, wifiPass;

// ---------------------------------------------------------------- 再起動の記録
// 再起動しても（電源が完全に切れない限り）消えないメモリに、直前の様子を書いておく
struct LastState {
  uint32_t magic, uptimeS;
  int32_t pan, tilt;
  uint32_t flags;  // 下の F_…
  uint32_t sum;
};
#define LAST_MAGIC 0xCA770500UL
#define F_SERVO 1     // サーボにパルスを出していた
#define F_MOVING 2    // サーボが動いていた
#define F_LASER 4     // レーザーを点けていた
#define F_PLANNED 8   // 自分から再起動した（書き換え・操作画面からの再起動など）
#define F_KNOWN 16    // サーボの向きが分かっていた
RTC_NOINIT_ATTR static LastState rtcState;
static LastState lastState = {};  // 起動したときに読み取った、再起動する直前の様子（magic が 0 なら残っていなかった）
static esp_reset_reason_t resetReason = ESP_RST_UNKNOWN;
static uint32_t bootCount = 0, brownoutCount = 0, crashCount = 0, powerOnCount = 0;

static uint32_t lastSum(const LastState &s) { return s.magic ^ (s.uptimeS * 31) ^ (uint32_t)(s.pan * 131) ^ (uint32_t)(s.tilt * 8191) ^ (s.flags << 24) ^ 0x5A5A5A5AUL; }

static void saveLastState(bool planned) {
  LastState s;
  s.magic = LAST_MAGIC;
  s.uptimeS = millis() / 1000;
  s.pan = lroundf(panAxis.pos);
  s.tilt = lroundf(tiltAxis.pos);
  s.flags = (servoOn ? F_SERVO : 0) | (servoOn && (panAxis.moving() || tiltAxis.moving()) ? F_MOVING : 0) | (laserOn ? F_LASER : 0) |
            (planned ? F_PLANNED : 0) | (panAxis.known && tiltAxis.known ? F_KNOWN : 0);
  s.sum = lastSum(s);
  rtcState = s;
}

static const char *resetName(esp_reset_reason_t r) {
  switch (r) {
    case ESP_RST_POWERON: return "poweron";    // 電源が入った（コネクタの接触不良による瞬断もここ）
    case ESP_RST_BROWNOUT: return "brownout";  // 電圧が下がった
    case ESP_RST_SW: return "software";
    case ESP_RST_PANIC: return "panic";
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT: return "watchdog";
    case ESP_RST_EXT: return "external";
    case ESP_RST_USB: return "usb";
    case ESP_RST_PWR_GLITCH: return "glitch";  // 電源の瞬間的な乱れ
    default: return "other";
  }
}

static uint32_t countUp(const char *key, bool add) {
  uint32_t n = prefs.getUInt(key, 0) + (add ? 1 : 0);
  if (add) prefs.putUInt(key, n);
  return n;
}

// 起動の最初に 1 回だけ呼ぶ
static void recordReset() {
  resetReason = esp_reset_reason();
  if (rtcState.magic == LAST_MAGIC && rtcState.sum == lastSum(rtcState)) lastState = rtcState;
  rtcState.magic = 0;
  String name = resetName(resetReason);
  bootCount = countUp("n_boot", true);
  brownoutCount = countUp("n_brown", name == "brownout" || name == "glitch");
  crashCount = countUp("n_crash", name == "panic" || name == "watchdog");
  powerOnCount = countUp("n_power", name == "poweron");
  if (lastState.magic && (lastState.flags & F_KNOWN)) {  // サーボは再起動の間も動かないので、最後の角度から動き出せる
    panAxis.pos = constrain(lastState.pan, PULSE_MIN_US, PULSE_MAX_US);
    tiltAxis.pos = constrain(lastState.tilt, PULSE_MIN_US, PULSE_MAX_US);
    panAxis.known = tiltAxis.known = true;
  }
  Serial.printf("起動 %lu 回目。再起動の理由: %s%s\n", (unsigned long)bootCount, name.c_str(),
                lastState.magic && (lastState.flags & F_MOVING) ? "（直前にサーボが動いていた）" : "");
}

// 異常で止まったときは、止まった場所の記録（コアダンプ）が ESP32 の中に自動で残る。最後の 1 回分を読んで /status に出す。
// pc・bt はプログラムの番地。同じ版の .elf と addr2line で、ソースの行に直せる（firmware/README.md）
static char crashJson[420] = "null";
static void readCrash() {
  static esp_core_dump_summary_t sum;  // 大きいのでスタックに置かない
  if (esp_core_dump_image_check() != ESP_OK || esp_core_dump_get_summary(&sum) != ESP_OK) return;
  String bt;
  char hex[16];
  for (uint32_t i = 0; i < sum.exc_bt_info.depth && i < 16; i++) {
    snprintf(hex, sizeof(hex), "%s0x%08lx", i ? " " : "", (unsigned long)sum.exc_bt_info.bt[i]);
    bt += hex;
  }
  sum.exc_task[sizeof(sum.exc_task) - 1] = 0;
  snprintf(crashJson, sizeof(crashJson), "{\"task\":\"%s\",\"cause\":%lu,\"pc\":\"0x%08lx\",\"bt\":\"%s\",\"cut\":%d,\"elf\":\"%.9s\"}",
           sum.exc_task, (unsigned long)sum.ex_info.exc_cause, (unsigned long)sum.exc_pc, bt.c_str(), sum.exc_bt_info.corrupted ? 1 : 0,
           (const char *)sum.app_elf_sha256);
}

static void restartNow() {
  saveLastState(true);
  ESP.restart();
}

// ---------------------------------------------------------------- ネットワーク（有線か Wi-Fi か）
static bool netConnected() { return wired ? ETH.linkUp() && ETH.hasIP() : WiFi.status() == WL_CONNECTED; }
static IPAddress netIp() { return wired ? ETH.localIP() : WiFi.localIP(); }
static String netMac() { return wired ? ETH.macAddress() : WiFi.macAddress(); }

// ---------------------------------------------------------------- 出力
static uint32_t pulseToDuty(int us) {
  const uint32_t maxDuty = (1UL << SERVO_RES_BITS) - 1;
  return (uint32_t)((uint64_t)us * maxDuty / (1000000UL / SERVO_FREQ_HZ));
}

static void setLaser(bool on) {
  laserOn = on;
  digitalWrite(LASER_PIN, on ? HIGH : LOW);
}

// 目標を受け取るだけ。実際のパルスは stepServos() が少しずつ近づける
static void setServos(bool on, int pan, int tilt) {
  panAxis.target = constrain(pan, PULSE_MIN_US, PULSE_MAX_US);
  tiltAxis.target = constrain(tilt, PULSE_MIN_US, PULSE_MAX_US);
  if (on && !servoOn) {
    servoOnAt = millis();
  } else if (!on && servoOn) {
    ledcWrite(PAN_PIN, 0);  // パルスを止めると保持をやめる（静止中のジッタ音・発熱を防ぐ）
    ledcWrite(TILT_PIN, 0);
    panAttached = tiltAttached = false;
    panAxis.vel = tiltAxis.vel = 0;
  }
  servoOn = on;
}

static void stepAxis(ServoAxis &axis, bool &attached, int pin, float dt) {
  int before = lroundf(axis.pos);
  if (!attached) axis.start();
  else axis.step(dt, servoSpeed, servoAccel);
  int now = lroundf(axis.pos);
  if (!attached || now != before) ledcWrite(pin, pulseToDuty(now));
  attached = true;
}

static void stepServos() {
  static unsigned long steppedAt = 0;
  unsigned long now = millis();
  if (!servoOn || now - steppedAt < SERVO_STEP_MS) return;
  float dt = fminf(now - steppedAt, 3 * SERVO_STEP_MS) / 1000.0f;  // 処理が遅れても、一度に大きく動かさない
  steppedAt = now;
  stepAxis(panAxis, panAttached, PAN_PIN, dt);
  if (tiltAttached || now - servoOnAt >= SERVO_STAGGER_MS) stepAxis(tiltAxis, tiltAttached, TILT_PIN, dt);
}

// サーボが狙いの近くまで来ているか（パルスを出していないときは動かないので、来ているとみなす）
static bool servoAimed() {
  if (!servoOn) return true;
  return millis() - servoOnAt >= SERVO_SETTLE_MS && panAxis.near(LASER_AIM_US) && tiltAxis.near(LASER_AIM_US);
}

static void applyLaser() {
  bool on = laserWanted && !updating && servoAimed();
  if (on != laserOn) setLaser(on);
}

static void setLed(uint8_t r, uint8_t g, uint8_t b) {
  rgbLedWrite(RGB_LED_PIN, r, g, b);
}

// 書き換え・再起動の前に、レーザーとサーボを確実に止めて指令を受け付けなくする
static void enterSafeState() {
  updating = true;
  laserWanted = false;
  setLaser(false);
  setServos(false, panAxis.target, tiltAxis.target);
}

// ---------------------------------------------------------------- 指令（UDP）
static void handleCommand(const char *line) {
  char key[48];
  unsigned long seq;
  int pan, tilt, servo, laser;
  if (updating) return;
  if (sscanf(line, "CT1 %47s %lu %d %d %d %d", key, &seq, &pan, &tilt, &servo, &laser) != 6) return;
  const char *expected = strlen(CATTOY_KEY) ? CATTOY_KEY : "-";
  if (strcmp(key, expected) != 0) return;
  lastCmdMs = millis();
  lastSeq = seq;
  cmdCount++;
  setServos(servo != 0, pan, tilt);
  laserWanted = laser != 0;
  applyLaser();
}

static void pollUdp() {
  char buf[128];
  int size;
  while ((size = udp.parsePacket()) > 0) {
    int n = udp.read(buf, sizeof(buf) - 1);
    if (n <= 0) continue;
    buf[n] = 0;
    handleCommand(buf);
  }
}

// ---------------------------------------------------------------- HTTP
static esp_err_t reply(httpd_req_t *req, const char *status, const char *text) {
  httpd_resp_set_status(req, status);
  httpd_resp_set_type(req, "text/plain; charset=utf-8");
  return httpd_resp_sendstr(req, text);
}

static esp_err_t replyNoCamera(httpd_req_t *req) {
  return reply(req, "503 Service Unavailable", "カメラが動いていません。カメラのケーブルを確認してください");
}

static esp_err_t captureHandler(httpd_req_t *req) {
  if (!cameraOk) return replyNoCamera(req);
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) {
    cameraFails = cameraFails + 1;
    httpd_resp_send_500(req);
    return ESP_FAIL;
  }
  cameraFails = 0;
  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  esp_err_t res = httpd_resp_send(req, (const char *)fb->buf, fb->len);
  esp_camera_fb_return(fb);
  return res;
}

// カメラの処理（cam_task）の作業用メモリーが、いちばん少ないときに何バイト残っていたか。0 に近いと、あふれて再起動する
static int camStackLeft() {
  TaskHandle_t t = xTaskGetHandle("cam_task");
  return t ? (int)uxTaskGetStackHighWaterMark(t) : -1;
}

static esp_err_t statusHandler(httpd_req_t *req) {
  static char json[2000];  // 状態を返すのはこのサーバーの 1 つの処理だけなので、使い回してよい
  const esp_partition_t *running = esp_ota_get_running_partition();
  snprintf(json, sizeof(json),
           "{\"fw\":\"%s\",\"built\":\"%s %s\",\"partition\":\"%s\",\"uptime_s\":%lu,\"link\":\"%s\",\"rssi\":%d,"
           "\"ssid\":\"%s\",\"ip\":\"%s\",\"mac\":\"%s\",\"laser\":%d,\"servo\":%d,\"pan_us\":%d,\"tilt_us\":%d,"
           "\"cmd_age_ms\":%lu,\"cmd_count\":%lu,\"button\":%lu,\"stream_clients\":%d,\"updating\":%d,\"trial\":%d,"
           "\"camera\":%d,\"camera_fails\":%d,\"free_heap\":%u,\"min_heap\":%u,\"free_psram\":%u,"
           "\"moving\":%d,\"speed\":%d,\"accel\":%d,\"phase\":%d,"
           "\"reset\":\"%s\",\"boots\":%lu,\"brownouts\":%lu,\"crashes\":%lu,\"power_ons\":%lu,"
           "\"last\":{\"known\":%d,\"planned\":%d,\"uptime_s\":%lu,\"servo\":%d,\"moving\":%d,\"laser\":%d},"
           "\"cam\":{\"gain\":%d,\"night\":%d,\"level\":%d,\"gain_max\":%d,\"night_max\":%d,\"quality\":%d,\"stack\":%d},"
           "\"reset_code\":%d,\"crash\":%s}",
           FW_VERSION, __DATE__, __TIME__, running ? running->label : "?", millis() / 1000, wired ? "eth" : "wifi",
           wired ? 0 : WiFi.RSSI(), wired ? "" : wifiSsid.c_str(), netIp().toString().c_str(), netMac().c_str(), laserOn ? 1 : 0, servoOn ? 1 : 0,
           (int)lroundf(panAxis.pos), (int)lroundf(tiltAxis.pos),
           millis() - lastCmdMs, cmdCount, buttonCount, streamClients, updating ? 1 : 0, newFirmware ? 1 : 0, cameraOk ? 1 : 0,
           cameraFails, (unsigned)ESP.getFreeHeap(), (unsigned)ESP.getMinFreeHeap(), (unsigned)ESP.getFreePsram(),
           servoOn && (panAxis.moving() || tiltAxis.moving()) ? 1 : 0, (int)servoSpeed, (int)servoAccel,
           ledc_get_hpoint((ledc_mode_t)(TILT_LEDC_CH / 8), (ledc_channel_t)(TILT_LEDC_CH % 8)),
           resetName(resetReason), (unsigned long)bootCount, (unsigned long)brownoutCount, (unsigned long)crashCount,
           (unsigned long)powerOnCount, lastState.magic ? 1 : 0, lastState.flags & F_PLANNED ? 1 : 0,
           (unsigned long)lastState.uptimeS, lastState.flags & F_SERVO ? 1 : 0, lastState.flags & F_MOVING ? 1 : 0,
           lastState.flags & F_LASER ? 1 : 0,
           camGain, camNight, camLevel, camGainMax, camNightMax, camQuality, camStackLeft(), (int)resetReason, crashJson);
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  return httpd_resp_send(req, json, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t streamHandler(httpd_req_t *req) {
  if (!cameraOk) return replyNoCamera(req);
  httpd_resp_set_type(req, "multipart/x-mixed-replace;boundary=frame");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  // 1 枚の最後の端数を、相手の返事を待たずにすぐ送る（待つと 1 枚ごとに約 40 ms 遅れることがある）
  int nodelay = 1;
  setsockopt(httpd_req_to_sockfd(req), IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));
  streamClients++;
  char part[96];
  esp_err_t res = ESP_OK;
  int failures = 0;
  while (res == ESP_OK) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) {
      cameraFails = cameraFails + 1;
      if (++failures >= 3) break;  // カメラが応答しない: 接続を切って NAS に再接続させる
      delay(10);
      continue;
    }
    failures = 0;
    cameraFails = 0;
    int n = snprintf(part, sizeof(part), "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n",
                     (unsigned)fb->len);
    res = httpd_resp_send_chunk(req, part, n);
    if (res == ESP_OK) res = httpd_resp_send_chunk(req, (const char *)fb->buf, fb->len);
    if (res == ESP_OK) res = httpd_resp_send_chunk(req, "\r\n", 2);
    esp_camera_fb_return(fb);
  }
  streamClients--;
  return res;
}

// ---------------------------------------------------------------- 遠隔メンテナンス
static bool authorized(httpd_req_t *req) {
  if (setupMode || strlen(CATTOY_KEY) == 0) return true;  // 設定用アクセスポイントでは、その接続パスワードで守る
  char key[64];
  if (httpd_req_get_hdr_value_str(req, "X-Cattoy-Key", key, sizeof(key)) != ESP_OK) return false;
  return strcmp(key, CATTOY_KEY) == 0;
}

// 書き換えたら「試運転」の印を付ける。新しい版は起動のたびに数え、ネットワークにつながったら印を消す。
// 3 回起動しても確定できない・1 分以内にネットワークにつながらない場合は、前の版に戻す。
// （ブートローダーの自動ロールバックが無効な Arduino 環境でも戻せるよう、自前でも行う）
static void armTrial() {
  const esp_partition_t *running = esp_ota_get_running_partition();
  prefs.putString("prev", running ? running->label : "");
  prefs.putUChar("trial", 1);
  prefs.putUChar("boots", 0);
  prefs.putUChar("camera", cameraOk ? 1 : 0);  // 新しい版でカメラが動かないとき、版のせいかどうかを見分ける
}

static void revertToPrevious(const char *reason) {
  Serial.printf("前の版に戻します: %s\n", reason);
  setLaser(false);
  prefs.putUChar("trial", 0);
  if (idfPendingVerify) esp_ota_mark_app_invalid_rollback_and_reboot();  // 戻らなければ下で自前で戻す
  String label = prefs.getString("prev", "");
  const esp_partition_t *prev =
      esp_partition_find_first(ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_ANY, label.c_str());
  if (prev && prev != esp_ota_get_running_partition()) esp_ota_set_boot_partition(prev);
  delay(200);
  restartNow();
}

static void confirmFirmware() {
  if (idfPendingVerify) esp_ota_mark_app_valid_cancel_rollback();
  if (newFirmware) {
    prefs.putUChar("trial", 0);
    Serial.println("この版で確定しました");
  }
  newFirmware = false;
}

static esp_err_t updateHandler(httpd_req_t *req) {
  if (!authorized(req)) return reply(req, "403 Forbidden", "key が違います");
  if (req->content_len <= 0) return reply(req, "400 Bad Request", "ファームウェアが空です");
  enterSafeState();
  Serial.printf("ファームウェアの書き換えを始めます（%u バイト）\n", (unsigned)req->content_len);
  if (!Update.begin(req->content_len, U_FLASH)) {
    updating = false;
    return reply(req, "500 Internal Server Error", Update.errorString());
  }
  char md5[40];
  if (httpd_req_get_hdr_value_str(req, "X-Cattoy-MD5", md5, sizeof(md5)) == ESP_OK) Update.setMD5(md5);
  static uint8_t buf[4096];
  size_t remaining = req->content_len;
  while (remaining > 0) {
    int r = httpd_req_recv(req, (char *)buf, remaining < sizeof(buf) ? remaining : sizeof(buf));
    if (r == HTTPD_SOCK_ERR_TIMEOUT) continue;
    if (r <= 0 || Update.write(buf, r) != (size_t)r) {
      Update.abort();
      updating = false;
      return reply(req, "500 Internal Server Error", "受信または書き込みに失敗しました");
    }
    remaining -= r;
  }
  if (!Update.end(true)) {  // MD5 が合わない・壊れたイメージならここで失敗し、今の版のまま動き続ける
    updating = false;
    return reply(req, "500 Internal Server Error", Update.errorString());
  }
  armTrial();
  Serial.println("書き換えました。再起動します");
  rebootAt = millis() + 500;
  return reply(req, "200 OK", "OK");
}

// 止まった場所の記録（コアダンプ）をそのまま送る。メモリの中身（合言葉などを含みうる）なので、合言葉を知っている相手だけに渡す
static esp_err_t coredumpHandler(httpd_req_t *req) {
  if (!authorized(req)) return reply(req, "403 Forbidden", "key が違います");
  size_t addr = 0, size = 0;
  if (esp_core_dump_image_get(&addr, &size) != ESP_OK) return reply(req, "404 Not Found", "記録はありません");
  httpd_resp_set_type(req, "application/octet-stream");
  static uint8_t buf[1024];
  for (size_t done = 0; done < size;) {
    size_t n = size - done < sizeof(buf) ? size - done : sizeof(buf);
    if (esp_flash_read(NULL, buf, addr + done, n) != ESP_OK || httpd_resp_send_chunk(req, (const char *)buf, n) != ESP_OK) return ESP_FAIL;
    done += n;
  }
  return httpd_resp_send_chunk(req, NULL, 0);
}

static esp_err_t rebootHandler(httpd_req_t *req) {
  if (!authorized(req)) return reply(req, "403 Forbidden", "key が違います");
  enterSafeState();
  rebootAt = millis() + 500;
  return reply(req, "200 OK", "OK");
}

// "a%20b+c" のような URL エンコードを戻す
static String urlDecode(const String &s) {
  String out;
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '+') {
      out += ' ';
    } else if (c == '%' && i + 2 < s.length()) {
      char hex[3] = {s[i + 1], s[i + 2], 0};
      out += (char)strtol(hex, NULL, 16);
      i += 2;
    } else {
      out += c;
    }
  }
  return out;
}

static String formValue(const String &body, const char *name) {
  String key = String(name) + "=";
  int start = body.startsWith(key) ? 0 : body.indexOf("&" + key);
  if (start < 0) return "";
  if (start > 0) start += 1;
  start += key.length();
  int end = body.indexOf('&', start);
  return urlDecode(end < 0 ? body.substring(start) : body.substring(start, end));
}

// "a=1&b=2" の形の本文を受け取る（512 バイトまで）
static bool readForm(httpd_req_t *req, String &out) {
  if (req->content_len <= 0 || req->content_len > 512) return false;
  char body[513];
  size_t got = 0;
  while (got < req->content_len) {
    int r = httpd_req_recv(req, body + got, req->content_len - got);
    if (r == HTTPD_SOCK_ERR_TIMEOUT) continue;
    if (r <= 0) return false;
    got += r;
  }
  body[got] = 0;
  out = body;
  return true;
}

// サーボの速さ・加速度を変えて保存する（音や電源の様子を見ながら、書き換えずに調整できるように）
static esp_err_t motionHandler(httpd_req_t *req) {
  if (!authorized(req)) return reply(req, "403 Forbidden", "key が違います");
  String body;
  if (!readForm(req, body)) return reply(req, "400 Bad Request", "speed=...&accel=... を送ってください");
  long speed = formValue(body, "speed").toInt(), accel = formValue(body, "accel").toInt();
  if (speed < SERVO_SPEED_MIN || speed > SERVO_SPEED_MAX || accel < SERVO_ACCEL_MIN || accel > SERVO_ACCEL_MAX)
    return reply(req, "400 Bad Request", "speed は 300〜20000、accel は 3000〜1000000 で指定してください");
  servoSpeed = speed;
  servoAccel = accel;
  prefs.putFloat("speed", servoSpeed);
  prefs.putFloat("accel", servoAccel);
  return reply(req, "200 OK", "OK");
}

// カメラの暗い所での動かし方を変えて保存する。送られた項目だけを変える
static esp_err_t cameraHandler(httpd_req_t *req) {
  if (!authorized(req)) return reply(req, "403 Forbidden", "key が違います");
  String body;
  if (!readForm(req, body)) return reply(req, "400 Bad Request", "gain=...&night=...&quality=... を送ってください");
  String g = formValue(body, "gain"), n = formValue(body, "night"), q = formValue(body, "quality");
  int gain = g.length() ? g.toInt() : camGainMax, night = n.length() ? n.toInt() : camNightMax;
  int quality = q.length() ? q.toInt() : camQuality;
  if (gain < 2 || gain > 128 || (gain & (gain - 1)) || night < 0 || night > 2 || quality < 8 || quality > 40)
    return reply(req, "400 Bad Request", "gain は 2・4・8…128、night は 0〜2、quality は 8〜40 で指定してください");
  camGainMax = gain;
  camNightMax = night;
  camQuality = quality;
  prefs.putInt("camgain", gain);
  prefs.putInt("camnight", night);
  prefs.putInt("camqual", quality);
  camChanged = true;
  return reply(req, "200 OK", "OK");
}

static esp_err_t wifiHandler(httpd_req_t *req) {
  if (!authorized(req)) return reply(req, "403 Forbidden", "key が違います");
  String body;
  if (!readForm(req, body)) return reply(req, "400 Bad Request", "ssid=...&pass=... を送ってください");
  String ssid = formValue(body, "ssid");
  String pass = formValue(body, "pass");
  if (ssid.length() == 0) return reply(req, "400 Bad Request", "ssid が空です");
  prefs.putString("ssid", ssid);
  prefs.putString("pass", pass);
  Serial.printf("Wi-Fi の設定を変更しました: %s（再起動します）\n", ssid.c_str());
  enterSafeState();
  rebootAt = millis() + 1000;
  return reply(req, "200 OK", "保存しました。再起動して新しい Wi-Fi につなぎます");
}

static const char SETUP_PAGE[] =
    "<!doctype html><html lang=\"ja\"><head><meta charset=\"utf-8\">"
    "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>cattoy の Wi-Fi 設定</title>"
    "<style>body{font-family:sans-serif;margin:24px;max-width:420px}input,button{width:100%;padding:10px;"
    "margin:6px 0 14px;font-size:16px;box-sizing:border-box}</style></head><body>"
    "<h2>cattoy の Wi-Fi 設定</h2><p>つなぐ Wi-Fi（2.4GHz 帯）を入力してください。</p>"
    "<form method=\"post\" action=\"/wifi\">SSID<input name=\"ssid\" required>"
    "パスワード<input name=\"pass\" type=\"password\"><button>保存して再起動</button></form></body></html>";

static esp_err_t setupPageHandler(httpd_req_t *req) {
  httpd_resp_set_type(req, "text/html; charset=utf-8");
  return httpd_resp_sendstr(req, SETUP_PAGE);
}

static void registerUri(httpd_handle_t server, const char *path, httpd_method_t method,
                        esp_err_t (*handler)(httpd_req_t *)) {
  httpd_uri_t uri = {};
  uri.uri = path;
  uri.method = method;
  uri.handler = handler;
  httpd_register_uri_handler(server, &uri);
}

static void registerGet(httpd_handle_t server, const char *path, esp_err_t (*handler)(httpd_req_t *)) {
  registerUri(server, path, HTTP_GET, handler);
}

static void startHttp() {
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.server_port = 80;
  config.ctrl_port = 32768;
  config.max_uri_handlers = 12;
  config.recv_wait_timeout = 15;  // ファームウェアの受信が途切れたときの待ち時間（秒）
  if (httpd_start(&ctrlHttpd, &config) == ESP_OK) {
    registerGet(ctrlHttpd, "/capture", captureHandler);
    registerGet(ctrlHttpd, "/status", statusHandler);
    registerUri(ctrlHttpd, "/update", HTTP_POST, updateHandler);
    registerUri(ctrlHttpd, "/reboot", HTTP_POST, rebootHandler);
    registerUri(ctrlHttpd, "/coredump", HTTP_POST, coredumpHandler);
    registerUri(ctrlHttpd, "/wifi", HTTP_POST, wifiHandler);
    registerUri(ctrlHttpd, "/motion", HTTP_POST, motionHandler);
    registerUri(ctrlHttpd, "/camera", HTTP_POST, cameraHandler);
  }
  // 映像は 1 本の接続が送り続けるので、静止画・状態とは別のサーバーにする
  config.server_port = 81;
  config.ctrl_port = 32769;
  if (httpd_start(&streamHttpd, &config) == ESP_OK) {
    registerGet(streamHttpd, "/stream", streamHandler);
  }
}

// ---------------------------------------------------------------- 初期化
static bool startCamera() {
  // カメラの部品は、映像の受け渡しがたまたま重なると警告文を出す（1 枚捨てるだけで、害はない）。ところが、その処理の
  // 作業用メモリーは 2 KB しかなく、文を組み立てるだけであふれて再起動する（0.6.0 で起きた）。文を出さないようにする
  esp_log_level_set("cam_hal", ESP_LOG_NONE);
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0;
  c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0 = Y2_GPIO_NUM;
  c.pin_d1 = Y3_GPIO_NUM;
  c.pin_d2 = Y4_GPIO_NUM;
  c.pin_d3 = Y5_GPIO_NUM;
  c.pin_d4 = Y6_GPIO_NUM;
  c.pin_d5 = Y7_GPIO_NUM;
  c.pin_d6 = Y8_GPIO_NUM;
  c.pin_d7 = Y9_GPIO_NUM;
  c.pin_xclk = XCLK_GPIO_NUM;
  c.pin_pclk = PCLK_GPIO_NUM;
  c.pin_vsync = VSYNC_GPIO_NUM;
  c.pin_href = HREF_GPIO_NUM;
  c.pin_sccb_sda = SIOD_GPIO_NUM;
  c.pin_sccb_scl = SIOC_GPIO_NUM;
  c.pin_pwdn = PWDN_GPIO_NUM;
  c.pin_reset = RESET_GPIO_NUM;
  c.xclk_freq_hz = 20000000;
  c.pixel_format = PIXFORMAT_JPEG;
  c.frame_size = FRAMESIZE_VGA;  // 640x480（NAS 側の camera.width / height と合わせる）
  c.jpeg_quality = 12;
  c.fb_count = 2;
  c.fb_location = CAMERA_FB_IN_PSRAM;
  c.grab_mode = CAMERA_GRAB_LATEST;  // 常に最新の 1 枚を渡す（遅れを溜めない）
  esp_err_t err = esp_camera_init(&c);
  if (err != ESP_OK) {
    Serial.printf("カメラの初期化に失敗しました: 0x%x\n", err);
    return false;
  }
  return true;
}

// OV2640 のレジスタ（0x1NN = センサー側、0x0NN = 画像処理側）
#define OV_GAIN 0x100
#define OV_COM9 0x114       // 上の 3 ビットが感度の上限（2 倍〜128 倍）
#define OV_ADDVSL 0x12d     // 1 枚に足す行数（下位・上位）。足した分だけ露光を長くできる
#define OV_ADDVSH 0x12e
#define OV_YAVG 0x12f       // 画面の平均の明るさ

static int gainTimes(int reg) {  // 感度のレジスタの値 → 倍率
  float g = 1 + (reg & 15) / 16.0f;
  for (int b = 4; b < 8; b++)
    if (reg >> b & 1) g *= 2;
  return lroundf(g);
}

// 部屋の明るさに合わせて、感度の上限・露光・画質を決める。loop() から呼ぶ。
// 感度はカメラが上限の範囲で自動で決める。ここでは、上限まで上げても暗いときに露光を延ばし、余ってきたら戻す
static void tuneCamera() {
  static unsigned long checkedAt = 0;
  static int darkCount = 0, brightCount = 0, quality = 0;
  if (!cameraOk || updating || millis() - checkedAt < CAM_CHECK_MS) return;
  checkedAt = millis();
  sensor_t *s = esp_camera_sensor_get();
  if (!s || s->id.PID != OV2640_PID) return;  // レジスタの番地が違うので、ほかのカメラには触らない
  int night = camNight;
  if (camChanged) {
    camChanged = false;
    int k = 0;
    while ((2 << k) < camGainMax) k++;
    s->set_reg(s, OV_COM9, 0xe0, k << 5);
    night = min(night, camNightMax);
    quality = 0;  // 書き直す
    darkCount = brightCount = 0;
  }
  int gain = s->get_reg(s, OV_GAIN, 0xff), level = s->get_reg(s, OV_YAVG, 0xff);
  if (gain < 0 || level < 0) return;  // 読めなかった
  camGain = gainTimes(gain);
  camLevel = level;
  bool full = camGain * 10 >= min(camGainMax, 32) * 9;  // カメラの感度は、上限を上げても約 31 倍まで
  darkCount = full && level < CAM_DARK_LEVEL ? darkCount + 1 : 0;
  brightCount = camGain * 4 <= constrain(camGainMax, 4, 32) ? brightCount + 1 : 0;  // 露光を半分に戻しても、感度 2 倍で補える
  if (darkCount >= 4 && night < camNightMax) night++, darkCount = 0;
  if (brightCount >= 4 && night > 0) night--, brightCount = 0;
  static int written = -1;
  if (night != written) {
    int lines = ((1 << night) - 1) * CAM_FRAME_LINES;
    s->set_reg(s, OV_ADDVSL, 0xff, lines & 0xff);
    s->set_reg(s, OV_ADDVSH, 0xff, lines >> 8);
    written = camNight = night;
  }
  // 境目で何度も切り替わらないよう、8 倍で切り替え、4 倍で戻す
  int q = camGain >= 8 ? max(camQuality, CAM_NOISY_QUALITY) : camGain <= 4 || quality == 0 ? camQuality : quality;
  if (q != quality) s->set_quality(s, quality = q);
}

// Arduino の既定では起動するとすぐ「この版で確定」になる。確定をネットワークにつながった後まで遅らせる
extern "C" bool verifyRollbackLater() { return true; }

static bool isNewFirmware() {
  const esp_partition_t *running = esp_ota_get_running_partition();
  esp_ota_img_states_t state;
  return running && esp_ota_get_state_partition(running, &state) == ESP_OK && state == ESP_OTA_IMG_PENDING_VERIFY;
}

// W5500 が挿してあれば有線でつなぐ。W5500 がない・IP がもらえないときは false（Wi-Fi を使う）
static bool connectEthernet(unsigned long timeoutMs) {
  Network.setHostname(CATTOY_HOSTNAME);
  if (!ETH.begin(ETH_PHY_W5500, 1, ETH_CS_PIN, ETH_INT_PIN, ETH_RST_PIN, SPI2_HOST, ETH_SCK_PIN, ETH_MISO_PIN,
                 ETH_MOSI_PIN, ETH_SPI_MHZ)) {
    Serial.println("W5500 が見つかりません（Wi-Fi でつなぎます）");
    return false;
  }
  Serial.print("有線 LAN に接続中");
  unsigned long start = millis();
  while (!(ETH.linkUp() && ETH.hasIP())) {
    unsigned long waited = millis() - start;
    if (waited > timeoutMs || (!ETH.linkUp() && waited > ETH_LINK_TIMEOUT_MS)) {
      Serial.println(ETH.linkUp() ? "\n有線 LAN で IP アドレスがもらえませんでした（Wi-Fi でつなぎます）"
                                  : "\nLAN ケーブルがつながっていません（Wi-Fi でつなぎます）");
      ETH.end();
      return false;
    }
    setLed(0, 10, 10);
    delay(250);
    setLed(0, 0, 0);
    delay(250);
    Serial.print(".");
  }
  WiFi.mode(WIFI_OFF);  // 有線のときは Wi-Fi を切って、ボードの 3.3V の消費を抑える
  Serial.printf("\n有線 LAN でつながりました。IP アドレス: %s（NAS の CATTOY_ESP32_HOST に書く）\n",
                ETH.localIP().toString().c_str());
  Serial.printf("MAC アドレス: %s（Wi-Fi のときとは違う。ルーターの DHCP 固定割り当てに登録すると IP が変わらなくなる）\n",
                ETH.macAddress().c_str());
  return true;
}

static bool connectWifi(unsigned long timeoutMs) {
  wifiSsid = prefs.getString("ssid", WIFI_SSID);  // /wifi で変えた設定があればそちらを使う
  wifiPass = prefs.getString("pass", WIFI_PASSWORD);
  WiFi.mode(WIFI_STA);
  WiFi.setHostname(CATTOY_HOSTNAME);
  WiFi.setSleep(false);  // 省電力モードは遅延が大きくなるので切る
  WiFi.setAutoReconnect(true);
  WiFi.begin(wifiSsid.c_str(), wifiPass.c_str());
  Serial.printf("Wi-Fi に接続中: %s", wifiSsid.c_str());
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED) {
    if (millis() - start > timeoutMs) {
      Serial.println("\nWi-Fi につながりませんでした");
      return false;
    }
    setLed(0, 0, 20);
    delay(250);
    setLed(0, 0, 0);
    delay(250);
    Serial.print(".");
  }
  Serial.printf("\n接続しました。IP アドレス: %s（NAS の CATTOY_ESP32_HOST に書く）\n",
                WiFi.localIP().toString().c_str());
  Serial.printf("MAC アドレス: %s（ルーターの DHCP 固定割り当てに登録すると IP が変わらなくなる）\n",
                WiFi.macAddress().c_str());
  return true;
}

// Wi-Fi につながらないとき: 設定用アクセスポイントを出し、スマホから SSID・パスワードを入れ直せるようにする
static void startSetupAp() {
  setupMode = true;
  WiFi.disconnect(true);
  WiFi.mode(WIFI_AP);
  const char *pass = strlen(CATTOY_KEY) >= 8 ? CATTOY_KEY : "cattoysetup";
  WiFi.softAP(SETUP_AP_SSID, pass);
  Serial.printf("設定用アクセスポイント %s（パスワード: CATTOY_KEY、8 文字未満なら cattoysetup）を出しました。"
                "スマホでつないで http://192.168.4.1/ を開いてください\n", SETUP_AP_SSID);
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  if (httpd_start(&ctrlHttpd, &config) == ESP_OK) {
    registerGet(ctrlHttpd, "/", setupPageHandler);
    registerGet(ctrlHttpd, "/status", statusHandler);
    registerUri(ctrlHttpd, "/wifi", HTTP_POST, wifiHandler);
  }
}

static void startOta() {
  ArduinoOTA.setHostname(CATTOY_HOSTNAME);
  if (strlen(CATTOY_KEY)) ArduinoOTA.setPassword(CATTOY_KEY);
  ArduinoOTA.onStart([]() { enterSafeState(); });
  ArduinoOTA.onEnd([]() {
    armTrial();
    saveLastState(true);
  });
  ArduinoOTA.onError([](ota_error_t) { updating = false; });
  ArduinoOTA.begin();
}

void setup() {
  // 起動直後から確実に消灯・停止しておく
  pinMode(LASER_PIN, OUTPUT);
  digitalWrite(LASER_PIN, LOW);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  Serial.begin(115200);
  delay(200);
  Serial.printf("\ncat-toy firmware %s\n", FW_VERSION);
  asm volatile("" ::"r"(CATTOY_FW_TAG));  // 目印がリンク時に削られないよう参照しておく

  prefs.begin("cattoy", false);
  recordReset();
  readCrash();
  camGainMax = prefs.getInt("camgain", CAM_GAIN);
  camNightMax = prefs.getInt("camnight", CAM_NIGHT);
  camQuality = prefs.getInt("camqual", CAM_QUALITY);
  servoSpeed = constrain(prefs.getFloat("speed", SERVO_SPEED_US), (float)SERVO_SPEED_MIN, (float)SERVO_SPEED_MAX);
  servoAccel = constrain(prefs.getFloat("accel", SERVO_ACCEL_US), (float)SERVO_ACCEL_MIN, (float)SERVO_ACCEL_MAX);
  idfPendingVerify = isNewFirmware();
  newFirmware = idfPendingVerify || prefs.getUChar("trial", 0) != 0;
  if (newFirmware) {
    uint8_t boots = prefs.getUChar("boots", 0) + 1;
    prefs.putUChar("boots", boots);
    Serial.printf("書き換え後の試運転中です（%u 回目の起動）。Wi-Fi につながったらこの版で確定します\n", boots);
    if (boots > 3) revertToPrevious("3 回起動しても確定できませんでした");
  }

  ledcAttachChannel(PAN_PIN, SERVO_FREQ_HZ, SERVO_RES_BITS, PAN_LEDC_CH);
  ledcAttachChannel(TILT_PIN, SERVO_FREQ_HZ, SERVO_RES_BITS, TILT_LEDC_CH);
  // 開始位置は、このあと ledcWrite() で幅を変えても保たれる
  ledc_set_duty_with_hpoint((ledc_mode_t)(TILT_LEDC_CH / 8), (ledc_channel_t)(TILT_LEDC_CH % 8), 0, TILT_PHASE);
  ledcWrite(PAN_PIN, 0);
  ledcWrite(TILT_PIN, 0);

  if (!psramFound()) Serial.println("警告: PSRAM が見つかりません（ボード設定の PSRAM を OPI PSRAM にしてください）");
  for (int i = 0; i < CAMERA_TRIES && !cameraOk; i++) {
    if (i) delay(1000);
    cameraOk = startCamera();
  }
  if (!cameraOk) {
    setLed(30, 0, 0);
    // 書き換える前は動いていたのなら、新しい版のせい。確定せずに再起動する（3 回続いたら前の版に戻る）
    if (newFirmware && prefs.getUChar("camera", 1)) {
      delay(5000);
      restartNow();
    }
    Serial.println("カメラなしで続けます（ケーブルを確認してください。状態の確認とファームウェアの書き換えはできます）");
  }
  wired = connectEthernet(ETH_TIMEOUT_MS);
  if (!wired && !connectWifi(newFirmware ? WIFI_TIMEOUT_NEW_FW_MS : WIFI_TIMEOUT_MS)) {
    if (newFirmware) revertToPrevious("新しい版でネットワークにつながりません");
    startSetupAp();
    return;
  }
  startOta();
  MDNS.addService("http", "tcp", 80);
  udp.begin(UDP_PORT);
  startHttp();
  confirmFirmware();
  if (cameraOk) setLed(0, 10, 0);
}

void loop() {
  if (rebootAt && (long)(millis() - rebootAt) >= 0) {
    setLaser(false);
    restartNow();
  }
  if (setupMode) {
    setLed(20, 0, 20);  // 紫=設定用アクセスポイントを出している
    if (millis() > SETUP_AP_TIMEOUT_MS) restartNow();
    delay(20);
    return;
  }
  ArduinoOTA.handle();
  pollUdp();
  stepServos();
  applyLaser();
  tuneCamera();

  // カメラなしで動いているときは、ときどき再起動して試し直す（書き換え中と、サーボ・レーザーを動かしている間は待つ）
  if (!cameraOk && !updating && !servoOn && !laserOn && millis() > CAMERA_RETRY_MS) restartNow();
  // 動いていたカメラが止まったときも、再起動して直す
  if (cameraOk && cameraFails >= CAMERA_FAIL_LIMIT && !updating && !servoOn && !laserOn) {
    Serial.println("カメラが応答しなくなったので再起動します");
    restartNow();
  }

  // 見張り役: NAS からの指令が途絶えたら止める
  unsigned long age = millis() - lastCmdMs;
  if (age > LASER_TIMEOUT_MS) {
    laserWanted = false;
    if (laserOn) setLaser(false);
  }
  if (servoOn && age > SERVO_TIMEOUT_MS) setServos(false, panAxis.target, tiltAxis.target);

  // 再起動に備えて、今の様子を書いておく
  static unsigned long notedAt = 0;
  if (millis() - notedAt >= 50) {
    notedAt = millis();
    saveLastState(false);
  }

  // 有線でつないだ後、LAN が切れたままなら再起動する（ケーブルが抜けたままなら、次は Wi-Fi でつなぐ）
  static unsigned long netLostAt = 0;
  if (netConnected()) {
    netLostAt = 0;
  } else if (netLostAt == 0) {
    netLostAt = millis() | 1;
  } else if (wired && millis() - netLostAt > ETH_LOST_RESTART_MS) {
    Serial.println("有線 LAN が切れたままなので再起動します");
    setLaser(false);
    restartNow();
  }

  // BOOT ボタン: 押された回数を数える（NAS が /status を見て ON/OFF を切り替える）
  static bool lastPressed = false;
  static unsigned long changedAt = 0;
  bool pressed = digitalRead(BUTTON_PIN) == LOW;
  if (pressed != lastPressed && millis() - changedAt > 50) {
    changedAt = millis();
    lastPressed = pressed;
    if (pressed) buttonCount++;
  }

  // LED: 赤=レーザー点灯中 / 緑=NAS とつながっている / 黄=NAS からの指令なし / 青点滅=Wi-Fi 接続中 / 水色点滅=有線 LAN 接続中 / 白=書き換え中
  //      赤点滅=カメラが動いていない
  static unsigned long ledAt = 0;
  if (millis() - ledAt > 200) {
    ledAt = millis();
    if (updating) setLed(15, 15, 15);
    else if (!netConnected()) {
      bool on = (millis() / 250) % 2;
      setLed(0, wired && on ? 10 : 0, on ? (wired ? 10 : 20) : 0);
    }
    else if (laserOn) setLed(25, 0, 0);
    else if (!cameraOk) setLed((millis() / 500) % 2 ? 25 : 0, 0, 0);
    else if (age < 2000) setLed(0, 10, 0);
    else setLed(10, 8, 0);
  }
  delay(2);
}
