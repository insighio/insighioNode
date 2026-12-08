import assert from "node:assert/strict"
import fs from "node:fs"
import test from "node:test"
import { setImmediate } from "node:timers"
import vm from "node:vm"
import { parse } from "@vue/compiler-sfc"

const source = fs.readFileSync(new URL("../src/views/aux/CustomNamingDialog.vue", import.meta.url), "utf8")
const script = parse(source).descriptor.script.content
  .replace(/^import .*$/gm, "")
  .replace("export default", "component =")

function makeDialog(initial, readings) {
  const data = new Map(Object.entries(initial))
  const alerts = []
  const requests = []
  const storage = {
    get: (key) => data.get(key),
    set: (key, value) => data.set(key, value),
    remove: (key) => data.delete(key),
    keys: () => Array.from(data.keys())
  }
  const context = {
    component: null,
    console: { log() {}, error() {} },
    getMapObject: () => [],
    showAlert: (message) => {
      alerts.push(message)
      return Promise.resolve()
    },
    fetchInternal: (path, timeout, method, body) => {
      requests.push({ path, body })
      if (path === "/device_measurements") return Promise.resolve({ ...readings.current })
      if (path === "/locked_measurements") return Promise.resolve(readings.snapshot)
      return Promise.resolve({})
    },
    setInterval,
    clearInterval
  }
  vm.runInNewContext(script, context)
  const component = context.component
  const dialog = { ...component.data(), $storage: storage, $refs: {}, $emit() {} }
  for (const [name, method] of Object.entries(component.methods)) dialog[name] = method.bind(dialog)
  for (const [name, getter] of Object.entries(component.computed)) {
    if (typeof getter === "function") Object.defineProperty(dialog, name, { get: getter.bind(dialog) })
  }
  const ready = dialog.initialize()
  return { dialog, data, alerts, ready, requests }
}

async function fetchValues(dialog) {
  dialog.executeMeasurements()
  await new Promise((resolve) => setImmediate(resolve))
}

test("locking captures only fetched readings and refresh preserves a missing locked alias", async () => {
  const readings = { current: { temp: { value: 20, unit: "Cel" }, humidity: { value: 40, unit: "%RH" } } }
  const { dialog, data, ready } = makeDialog({ network: "wifi", "meas-gps-enabled": "True" }, readings)
  await ready
  await fetchValues(dialog)
  dialog.measurements.find((measurement) => measurement.name === "temp").alias = "outside"
  dialog.setLockEnabled(true)
  dialog.storeData()
  assert.equal(data.get("meas-locked"), "True")
  assert.deepEqual(JSON.parse(JSON.stringify(data.get("meas-lock-snapshot"))), { temp: "Cel", humidity: "%RH" })

  readings.snapshot = data.get("meas-lock-snapshot")
  const { dialog: reopened, data: reopenedData, ready: reopenedReady, requests } = makeDialog(
    { network: "wifi", "meas-locked": "True", "meas-name-ext-mapping": data.get("meas-name-ext-mapping") },
    readings
  )
  await reopenedReady
  readings.current = { humidity: { value: 41, unit: "%RH" } }
  await fetchValues(reopened)
  const tempConfig = requests.find((request) => request.path === "/save-config-temp").body.queryParams
  assert.equal(tempConfig["meas-locked"], "True")
  assert.equal(tempConfig["meas-lock-snapshot"], undefined)
  assert.equal(reopened.measurements.find((measurement) => measurement.name === "temp").alias, "outside")
  reopened.storeData()
  assert.equal(reopenedData.get("meas-name-ext-mapping").temp.alias, "outside")
  assert.deepEqual(JSON.parse(JSON.stringify(reopened.lockedMeasurements)), { temp: "Cel", humidity: "%RH" })

  reopened.updateLock()
  assert.deepEqual(JSON.parse(JSON.stringify(reopened.lockedMeasurements)), { humidity: "%RH" })
  reopened.setLockEnabled(false)
  reopened.storeData()
  assert.equal(reopened.$storage.get("meas-locked"), "False")
})

function makeApply(initial, failingPath) {
  const source = fs.readFileSync(new URL("../src/views/Step-7-apply.vue", import.meta.url), "utf8")
  const script = parse(source).descriptor.script.content.replace(/^import .*$/gm, "").replace("export default", "component =")
  const requests = []
  const context = {
    component: null,
    console: { log() {}, error() {} },
    fetchInternal: (path, timeout, method, body) => {
      requests.push({ path, body })
      if (path === failingPath) return Promise.reject(new Error("request failed"))
      return Promise.resolve({})
    }
  }
  vm.runInNewContext(script, context)
  const data = new Map(Object.entries(initial))
  const storage = {
    get: (key) => data.get(key),
    keys: () => Array.from(data.keys()),
    clear: () => data.clear()
  }
  const dialog = { ...context.component.data(), $storage: storage }
  for (const [name, method] of Object.entries(context.component.methods)) dialog[name] = method.bind(dialog)
  return { dialog, data, requests }
}

for (const enabled of [true, false]) {
  test(`applying saves the snapshot first with locking ${enabled ? "enabled" : "disabled"}`, async () => {
    const snapshot = { temp: "Cel" }
    const initial = { "meas-locked": enabled ? "True" : "False", "meas-lock-snapshot": snapshot }
    const { dialog, requests } = makeApply(initial)
    await dialog.apply()
    assert.deepEqual(requests.map((request) => request.path), ["/locked_measurements", "/save-config", "/reboot"])
    assert.equal(requests[0].body.enabled, enabled)
    assert.deepEqual(requests[0].body.measurements, enabled ? snapshot : null)
    const configRequest = requests[1].body
    assert.equal(configRequest.queryParams["meas-locked"], enabled ? "True" : "False")
    assert.equal(configRequest.queryParams["meas-lock-snapshot"], undefined)
    assert.equal(configRequest.lockedMeasurements, undefined)
  })
}

test("snapshot save failure prevents configuration apply and preserves the draft", async () => {
  const { dialog, data, requests } = makeApply(
    { "meas-locked": "True", "meas-lock-snapshot": { temp: "Cel" } },
    "/locked_measurements"
  )
  await dialog.apply()
  assert.deepEqual(requests.map((request) => request.path), ["/locked_measurements"])
  assert.match(dialog.saveError, /locked measurements/i)
  assert.equal(data.get("meas-locked"), "True")
})

test("configuration failure preserves the draft after saving the snapshot", async () => {
  const { dialog, data, requests } = makeApply(
    { "meas-locked": "True", "meas-lock-snapshot": { temp: "Cel" } },
    "/save-config"
  )
  await dialog.apply()
  assert.deepEqual(requests.map((request) => request.path), ["/locked_measurements", "/save-config"])
  assert.match(dialog.saveError, /snapshot may already have been saved/i)
  assert.equal(data.get("meas-locked"), "True")
})

test("binary networks retain the saved lock but cannot enable it", async () => {
  const { dialog, ready } = makeDialog({ network: "lora", "meas-locked": "True" }, { current: {}, snapshot: { temp: "Cel" } })
  await ready
  assert.equal(dialog.lockSupported, false)
  assert.equal(dialog.lockEnabled, true)
  assert.equal(dialog.hasFetchedValues, undefined)
})

test("reopening a lock does not copy its unchanged units into the cloud configuration", async () => {
  const { dialog, data, ready } = makeDialog(
    { network: "wifi", "meas-locked": "True" },
    { current: {}, snapshot: { temp: "Cel", humidity: "%RH" } }
  )
  await ready
  assert.equal(dialog.validateMyForm(), true)
  assert.deepEqual(JSON.parse(JSON.stringify(data.get("meas-name-ext-mapping"))), {})
  assert.deepEqual(JSON.parse(JSON.stringify(data.get("meas-lock-snapshot"))), { temp: "Cel", humidity: "%RH" })
})

test("locking rejects colliding output names", async () => {
  const readings = { current: { temp: { value: 20 }, humidity: { value: 40 } } }
  const { dialog, alerts, ready } = makeDialog({ network: "cellular" }, readings)
  await ready
  await fetchValues(dialog)
  dialog.setLockEnabled(true)
  dialog.measurements.find((measurement) => measurement.name === "temp").alias = "humidity"
  assert.equal(dialog.validateMyForm(), false)
  assert.match(alerts[0], /unique/)
})
