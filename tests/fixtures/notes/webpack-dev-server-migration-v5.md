# Migration guide

This document serves as a migration guide for `webpack-dev-server@5.0.0`.

## ⚠ BREAKING CHANGES

- Minimum supported `Node.js` version is `18.12.0`.
- Minimum supported `webpack` version is `5.0.0`.
- Minimum compatible `webpack-cli` version is `5.0.0` but we recommend using the latest version.
- The `http2` and `https` options were removed in favor of [the `server` option](https://webpack.js.org/configuration/dev-server/#devserverserver).

  v4:

  ```js
  module.exports = {
    devServer: {
      http2: true,
      https: {
        ca: "./path/to/server.pem",
        pfx: "./path/to/server.pfx",
        key: "./path/to/server.key",
        cert: "./path/to/server.crt",
        passphrase: "webpack-dev-server",
        requestCert: true,
      },
    },
  };
  ```

  v5:

  ```js
  module.exports = {
    // ...
    devServer: {
      server: {
        type: "spdy", // or use 'https'
        options: {
          ca: "./path/to/server.pem",
          pfx: "./path/to/server.pfx",
          key: "./path/to/server.key",
          cert: "./path/to/server.crt",
          passphrase: "webpack-dev-server",
          requestCert: true,
        },
      },
    },
  };
  ```

- The `server.options.cacert` option was removed in favor of the `server.options.ca` option.

  v4:

  ```js
  module.exports = {
    // ...
    devServer: {
      server: {
        type: "https", // or use 'https'
        options: {
          cacert: "./path/to/server.pem",
        },
      },
    },
  };
  ```

  v5:

  ```js
  module.exports = {
    // ...
    devServer: {
      server: {
        type: "https",
        options: {
          ca: "./path/to/server.pem",
        },
      },
    },
  };
  ```

- The `onAfterSetupMiddleware` and `onBeforeSetupMiddleware` options were removed in favor of [the `setupMiddlewares` option](https://webpack.js.org/configuration/dev-server/#devserversetupmiddlewares).

  v4:

  ```js
  module.exports = {
    // ...
    devServer: {
      onAfterSetupMiddleware(devServer) {
        if (!devServer) {
          throw new Error("webpack-dev-server is not defined");
        }

        devServer.app.get("/some/after-path", (req, res) => {
          res.json({ custom: "response" });
        });
      },
      onBeforeSetupMiddleware(devServer) {
        if (!devServer) {
          throw new Error("webpack-dev-server is not defined");
        }

        devServer.app.get("/some/before-path", (req, res) => {
          res.json({ custom: "response" });
        });
      },
    },
  };
  ```

  v5:

  ```js
  module.exports = {
    // ...
    devServer: {
