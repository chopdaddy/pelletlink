idf_component_register(SRCS "main.c" "radio.c" "net.c"
                       INCLUDE_DIRS "."
                       REQUIRES ieee802154 nvs_flash esp_driver_usb_serial_jtag esp_timer vfs
                                esp_wifi esp_netif esp_event)
