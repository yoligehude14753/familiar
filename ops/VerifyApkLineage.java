// 校验 APK 内嵌的签名历史、数据继承和当前证书，拒绝仅用新证书签名的包。
// 由 ops/apk_check.sh 调用，参数依次为 APK、轮换证明、旧指纹、新指纹。
// 依赖 JDK 17+ 和 SDK build-tools 自带的 apksigner.jar。
import com.android.apksig.ApkVerifier;
import com.android.apksig.SigningCertificateLineage;
import java.io.File;
import java.security.MessageDigest;
import java.security.cert.X509Certificate;
import java.util.Arrays;
import java.util.HexFormat;

class VerifyApkLineage {
    static String pin(X509Certificate cert) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(cert.getEncoded()));
    }

    public static void main(String[] args) throws Exception {
        var expected = SigningCertificateLineage.readFromFile(new File(args[1]));
        var chain = expected.getCertificatesInLineage();
        if (chain.size() != 2 || !pin(chain.get(0)).equals(args[2]) || !pin(chain.get(1)).equals(args[3]))
            throw new SecurityException("轮换证明与发布指纹不一致");
        var old = expected.getSignerCapabilities(chain.get(0));
        // Android 11 校验 AndroidX 动态接收器声明的同名签名权限，缺少此能力会拒绝升级。
        if (!old.hasInstalledData() || !old.hasPermission() || old.hasRollback())
            throw new SecurityException("轮换必须继承安装数据和签名权限，且禁止回滚");
        // 从应用最低 Android 版本开始验证，避免仅 Android 13+ 能看到新签名。
        var result = new ApkVerifier.Builder(new File(args[0])).setMinCheckedPlatformVersion(29).build().verify();
        var lineage = result.getSigningCertificateLineage();
        if (!result.isVerified() || !result.isVerifiedUsingV3Scheme() || result.isVerifiedUsingV31Scheme()
                || result.getSignerCertificates().size() != 1 || !result.getSignerCertificates().get(0).equals(chain.get(1))
                || lineage == null || !Arrays.equals(expected.encodeSigningCertificateLineage(), lineage.encodeSigningCertificateLineage()))
            throw new SecurityException("APK 未携带完整的发布签名轮换证明");
    }
}
