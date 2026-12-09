<template>
  <div class="panel-body ui-pt-1">
    <div v-if="isLoading" class="loading loading-lg"></div>
    <div class="empty">
      <div v-show="!isLoading && !saveError" class="empty-icon">
        <i class="icon icon-2x icon-check"></i>
      </div>
      <p v-if="isLoading" class="empty-title h5">Applying Configuration...</p>
      <div v-else-if="saveError">
        <p class="empty-title h5">Configuration could not be confirmed</p>
        <p class="toast toast-error" role="alert">{{ saveError }}</p>
        <button class="btn btn-primary apply-retry" @click="apply">Try again</button>
      </div>
      <div v-else>
        <p class="empty-title h5">Configuration Applied</p>
        <p class="empty-subtitle">The device will soon reboot to the desired configuration.</p>
      </div>

      <div class="empty-action mobile-wizard-actions" v-if="!isLoading">
        <button class="btn" @click="startOver">Start over</button>
        <button v-if="saveError" class="btn btn-primary apply-mobile-retry" @click="apply">Try again</button>
      </div>
    </div>
  </div>
</template>

<script>
import { fetchInternal } from "@/js/utils.js"

export default {
  name: "Step7Apply",
  data() {
    return {
      isLoading: true,
      saveError: ""
    }
  },
  mounted() {
    this.apply()
  },
  methods: {
    async apply() {
      this.isLoading = true
      this.saveError = ""
      const encodedParams = {}
      const config = {}
      let isConfigValid = false
      let requestFileSystemOptimization = this.$storage.get("request_fs_optimization")

      this.$storage.keys().forEach((key) => {
        if (key.startsWith("meas-lock-snapshot")) return
        let value = this.$storage.get(key)

        if (typeof value === "object") {
          value = JSON.stringify(value)
        }

        if (value === undefined || value === null || (value === "null" && key !== "meas-lock-missing-value")) return

        isConfigValid = true
        if (key === "wifi-ssid" || key === "wifi-pass") {
          encodedParams[key] = encodeURIComponent(value)
          config[key] = value.replaceAll("\\", "\\\\").replaceAll("'", "\\'")
        } else if (
          key === "meas-name-mapping" ||
          key === "meas-lock-missing-value" ||
          key === "meas-name-ext-mapping" ||
          key === "meas-keyvalue" ||
          key === "meas-sdi12" ||
          key === "meas-modbus" ||
          key === "meas-adc" ||
          key === "meas-pulseCounter" ||
          key === "system-settings" ||
          key === "secondary-measurement-transmission-info"
        ) {
          encodedParams[key] = encodeURIComponent(value)
          config[key] = value
        } else config[key] = value
      })

      if (!isConfigValid) {
        this.startOver()
        return
      }

      const lockEnabled =
        config["meas-locked"] === "True" || config["meas-locked"] === "true" || config["meas-locked"] === true
      try {
        await fetchInternal("/locked_measurements", 30000, "POST", {
          enabled: lockEnabled,
          measurements: lockEnabled ? this.$storage.get("meas-lock-snapshot") : null
        })
      } catch (err) {
        console.error("Error saving locked measurements:", err)
        this.isLoading = false
        if (err.status === 400) {
          this.saveError = "The locked measurements are invalid. Return to step 4 and fetch values again."
        } else if (err.status) {
          this.saveError = "The device could not save locked measurements. Try again or check device storage."
        } else {
          this.saveError =
            "Could not confirm the locked measurements were saved. Check the device connection and try again."
        }
        return
      }

      try {
        await fetchInternal(
          "/save-config",
          30000,
          "POST",
          { queryParams: config, encodedParams, requestFileSystemOptimization },
          "json"
        )
        this.$storage.clear()
        this.requestReboot()
      } catch (err) {
        console.error("Error saving config:", err)
        this.isLoading = false
        if (err.code === "configuration_validation_failed") {
          this.saveError =
            "The device could not validate the configuration. Check the settings for invalid values or formatting, and verify any required measurement data."
        } else if (err.code === "configuration_storage_failed") {
          this.saveError = "The device could not write the configuration. Check device storage and try again."
        } else if (err.status) {
          this.saveError = `The device reported an error while applying the configuration (HTTP ${err.status}). Check the device logs.`
        } else if (err.code === "timeout") {
          this.saveError =
            "The device did not respond in time. Check the connection; the configuration may already have been applied. Verify it before retrying."
        } else {
          this.saveError =
            "Could not receive a response from the device. Check the connection; the configuration may already have been applied. Verify it before retrying."
        }
        this.saveError += " The locked measurement snapshot may already have been saved."
      }
    },
    requestReboot() {
      this.isLoading = false

      fetchInternal("/reboot", 30000, "POST", {}, "json")
        .then((res) => console.log(res))
        .catch((err) => {
          console.log("error rebooting: ", err)
        })
    },
    startOver() {
      this.$nextTick(() => {
        this.$storage.clear()
        this.tabActive = 0
        this.$storage.set("activeTab", this.tabActive)
        window.location.reload()
      })
    }
  }
}
</script>
