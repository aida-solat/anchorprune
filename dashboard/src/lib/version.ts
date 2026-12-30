// Version of the dashboard itself. The API/service version is reported
// separately by GET /health, so the two layers are never conflated in the UI.
import metadata from "../../package.json";

export const DASHBOARD_VERSION = metadata.version;
