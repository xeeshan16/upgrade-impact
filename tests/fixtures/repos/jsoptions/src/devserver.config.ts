import type { Configuration } from "webpack-dev-server";

export const devServer = {
  server: { type: "https", options: { cacert: "ca.pem" } },
} satisfies Configuration;
