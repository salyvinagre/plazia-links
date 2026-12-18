"""Runtime owns provider identity, export and lifecycle."""

from shared_observability.telemetry import (
    ConfiguredTelemetryFactory,
    OtlpEndpointResolver,
    TelemetryService,
)

from app.platform.settings import ServiceSettings


def build_telemetry(config: ServiceSettings, role: str) -> TelemetryService:
    headers = config.telemetry_otlp_headers.get_secret_value()
    if config.environment in {"preview", "production"}:
        if config.telemetry_export_driver != "otel":
            raise ValueError("Managed Links requires OpenTelemetry")
        OtlpEndpointResolver(config).require_collector(
            headers, direct=config.environment == "production"
        )
    return ConfiguredTelemetryFactory.build(
        {
            "telemetry_export_driver": config.telemetry_export_driver,
            "telemetry_otlp_endpoint": config.telemetry_otlp_endpoint,
            "telemetry_otlp_headers": headers,
            "telemetry_otlp_logs_endpoint": config.telemetry_otlp_logs_endpoint,
            "telemetry_otlp_metrics_endpoint": config.telemetry_otlp_metrics_endpoint,
            "telemetry_otlp_traces_endpoint": config.telemetry_otlp_traces_endpoint,
            "telemetry_otlp_timeout_seconds": config.telemetry_otlp_timeout_seconds,
            "telemetry_metric_export_interval_millis": (
                config.telemetry_metric_export_interval_millis
            ),
            "telemetry_service_name": "plazia-links",
            "telemetry_service_version": "0.2.0",
            "telemetry_service_namespace": "plazia",
            "telemetry_deployment_environment_name": config.environment,
        },
        instrumentation_scope=f"links.{role}",
    )
