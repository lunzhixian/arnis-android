# 调试签名密钥

`arnis-debug.p12` 是构建 APK 用的 **debug 密钥**（PKCS12，别名 `androiddebugkey`，口令 `android`）。

放进仓库是为了让每次构建的签名一致：签名一变，新 APK 就装不上旧版本，只能卸载重装，
而卸载会连 `Android/data/com.louisdev.arnis` 一起删掉——里面是生成好的世界。
Android 自带的 `~/.android/debug.keystore` 也是公开口令 `android`，debug 签名本来就不保密。

要换成自己的密钥：删掉这个文件，`apksigner sign` 的参数换成你的 keystore 与口令
（在 `.github/workflows/build-arnis-android.yml` 的 “Sign with the debug key” 一步）。
换密钥后第一次安装必须卸载旧版。
