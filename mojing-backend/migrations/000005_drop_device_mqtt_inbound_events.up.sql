-- Drop unused backend.device_mqtt_inbound_events table per architecture convergence Ticket 10
DROP TABLE IF EXISTS backend.device_mqtt_inbound_events CASCADE;
