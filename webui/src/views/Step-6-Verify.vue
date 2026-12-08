<template>
  <div class="panel-body ui-pt-1">
    <div class="empty">
      <div class="empty-icon">
        <i class="icon icon-2x icon-download"></i>
      </div>
      <p class="empty-title h5">Configuration Ready</p>
      <p class="empty-subtitle">
        The configuration is ready to be applied. By pressing the <span class="text-bold">Finish</span> button the
        device will reboot and start operating with the desired settings.
      </p>
      <div class="empty-action mobile-wizard-actions">
        <button class="btn btn-primary verify-back" @click="requestGoBack()">Back</button>
        <button class="btn btn-primary" @click="requestGoNext()">Finish</button>
      </div>

      <SDivider label="Key/Values" class="ui-mt-1" />
      <div class="columns" style="border-color: #c8c8c8">
        <div class="column col-6 col-sm-12">
          <table class="table">
            <tbody>
              <tr v-for="(config, index) in configToStoreOdd" :key="index">
                <td style="background-color: #e0e0e0">{{ config.key }}</td>
                <td>{{ config.value }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="column col-6 col-sm-12">
          <table class="table">
            <tbody>
              <tr v-for="(config, index) in configToStoreEven" :key="index">
                <td style="background-color: #e0e0e0">{{ config.key }}</td>
                <td>{{ config.value }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import CommonTools from "@/components/mixins/CommonTools.vue"
import SDivider from "@/components/SDivider.vue"

export default {
  name: "Step6Verify",
  mixins: [CommonTools],
  components: {
    SDivider
  },
  data() {
    return {
      // Add your component data here
      configToStore: [],
      configToStoreOdd: [],
      configToStoreEven: []
    }
  },
  mounted() {
    this.initializeValues()
  },
  methods: {
    // Add your component methods here
    initializeValues() {
      this.configToStore = []
      this.configToStoreOdd = []
      this.configToStoreEven = []
      this.$storage.keys().forEach((key, index) => {
        if (key == "meas-lock-snapshot") return

        const item = { key: key, value: this.$storage.get(key) }

        if (item.value === undefined || item.value === null || item.value === "null") return

        this.configToStore.push(item)
        if (index % 2 === 0) {
          this.configToStoreOdd.push(item)
        } else {
          this.configToStoreEven.push(item)
        }
      })
    }
  }
}
</script>
