import { readFileSync } from "node:fs";

function httpsOptions() {
  return process.env.HTTPS === "true" ? { cert: readFileSync("cert.pem") } : false;
}

export default function config(proxy) {
  return {
    compress: true,
    https: httpsOptions(),
    proxy,
    client: {
      overlay: false,
    },
  };
}
