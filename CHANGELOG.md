# Changelog

## 1.0.2 — 2026-12-18

### Añadido

- El control de encendido/apagado puede usarse aunque no haya datos de estado disponibles.
- Las escrituras de encendido/apagado usan un proceso independiente y no esperan a un intento de conexión en curso.

### Cambiado

- Se eliminó el botón de función Automático, no soportado; Ventilador y Purificador ocupan ahora toda la fila de funciones.
- Las secciones conservan sus iconos y el estilo de hover de los controles seleccionados.
- Las opciones del temporizador usan la primera columna para Apagado en ambas filas y desplazan las 7 horas y opciones posteriores hacia la derecha.
- Los recursos y el nombre del ejecutable usan `philips3220-10-airctrl-gui`.
- Las traducciones se almacenan en `assets/translations/` en lugar de módulos Python en la raíz.
- La configuración de build y la documentación usan los nuevos nombres de la aplicación y el ejecutable.

### Corregido

- Los controles seleccionados ya no pasan a un hover gris neutro.
- El nivel de brillo Apagado envía los controles necesarios para apagar la luz ambiental.
- Al seleccionar un tono después de apagar el brillo, se restaura el nivel de brillo previo o Automático como alternativa.
- Las referencias de build y inicio se actualizaron para el ejecutable empaquetado.
