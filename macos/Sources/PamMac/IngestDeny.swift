// 摄取的硬拒绝（FAMILIAR C0/C1' 设计 §2.2，借 Muse 凭证目录拒绝 + Orca 密码管理器黑名单）：代码层判断，优先于任何开关，
// 用户在设置里屏蔽的文件夹（BlockedPaths / Store.blockedFolders）同样挡。文件源另有一层「记什么」的规则（IngestFileRules）：
// 只记文档类文件，点目录、~/Library、依赖 / 构建 / 缓存目录、应用包不进，代码仓库只记仓库根。
// 只依赖 Foundation（+ BlockedPaths.swift），可单独编译测试（macos/scripts/test_ingest.sh）。
import Foundation

enum IngestDeny {
    /// 凭证与密钥目录（相对家目录）：不读、不记元数据、不进 FSEvents；节点读文件、跑命令也拒（CredentialGuard）。
    /// Core 的 core/src/pam/guard/credpaths.py 是同一份名单，test_credpaths.py 逐项比对
    static let credentialDirs = [
        ".ssh", ".gnupg", ".aws", ".config/gh", ".password-store", ".docker/config.json", ".kube/config",
        "Library/Keychains",
        // 密码管理器数据目录
        "Library/Group Containers/2BUA8C4S2C.com.1password", "Library/Group Containers/2BUA8C4S2C.com.agilebits",
        "Library/Application Support/1Password", "Library/Application Support/Bitwarden",
        "Library/Application Support/Dashlane", "Library/Application Support/LastPass", "Library/Application Support/NordPass",
        "Library/Application Support/Proton Pass",
    ]

    /// 路径里任何一段（不分大小写）含这些就当密码管理器数据：容器 / 组容器名带 bundle id，版本和团队前缀各家不一
    static let passwordManagerMarks = ["1password", "onepassword", "agilebits", "bitwarden", "dashlane", "lastpass", "nordpass",
                                       "proton pass", "protonpass", "proton.pass"]

    /// 浏览器凭据库（Cookies / Login Data / Web Data 及其日志文件）、Firefox 的同类文件：按文件名拒，在哪个目录都一样
    static let credentialFiles: Set<String> = [
        "cookies", "cookies-journal", "cookies-wal", "safe browsing cookies", "safe browsing cookies-journal",
        "login data", "login data-journal", "login data-wal", "login data for account", "login data for account-journal",
        "web data", "web data-journal", "web data-wal", "trust tokens", "trust tokens-journal",
        "key3.db", "key4.db", "logins.json", "cookies.sqlite", "cookies.sqlite-wal", "cert9.db", "signons.sqlite",
        "cookies.binarycookies", "login.keychain-db", "metadata.keychain-db",
    ]

    /// 密码管理器 App 的 bundle id（前台被动观察跳过）
    static func passwordManager(bundleID: String?) -> Bool {
        guard let b = bundleID?.lowercased(), !b.isEmpty else { return false }
        return passwordManagerMarks.contains { b.contains($0.replacingOccurrences(of: " ", with: "")) }
            || ["com.agilebits.", "com.1password.", "com.bitwarden.", "com.dashlane.", "com.lastpass.", "com.nordsec.nordpass", "me.proton.pass"]
                .contains { b.hasPrefix($0) }
    }

    static func home() -> String { NSHomeDirectory() }

    /// 硬拒绝：凭证目录、密码管理器数据、浏览器凭据库文件、用户屏蔽的文件夹
    static func denied(_ path: String, home: String = home(), blocked: [String] = []) -> Bool {
        let p = (path as NSString).standardizingPath
        let lower = p.lowercased()
        let h = (home as NSString).standardizingPath
        for d in credentialDirs + [".Trash"] {
            let full = (h as NSString).appendingPathComponent(d).lowercased()
            if lower == full || lower.hasPrefix(full + "/") { return true }
        }
        let comps = lower.split(separator: "/").map(String.init)
        if let last = comps.last, credentialFiles.contains(last) { return true }
        if comps.contains(where: { c in passwordManagerMarks.contains { c.contains($0) } }) { return true }
        if !blocked.isEmpty, BlockedPaths.match(p, in: blocked) != nil { return true }
        return false
    }

    /// 像密钥的文件：只记元数据，不交给解析器深读
    static func secretLike(_ name: String) -> Bool {
        let n = name.lowercased()
        if n == ".env" || n.hasPrefix(".env.") || n.hasSuffix(".env") { return true }
        if [".netrc", ".npmrc", ".pypirc", ".git-credentials", ".pgpass", ".my.cnf", "credentials", "credentials.json",
            "service-account.json", ".htpasswd"].contains(n) { return true }
        if n.hasPrefix("id_rsa") || n.hasPrefix("id_ed25519") || n.hasPrefix("id_ecdsa") || n.hasPrefix("id_dsa") { return true }
        let ext = (n as NSString).pathExtension
        return ["pem", "key", "p12", "pfx", "keystore", "jks", "kdbx", "ovpn", "gpg", "asc", "token", "secret"].contains(ext)
    }

    /// 文本类（交给 C0-5 解析器做内容抽取的候选）
    static let textExts: Set<String> = [
        "md", "markdown", "txt", "text", "rtf", "pdf", "doc", "docx", "pptx", "ppt", "xlsx", "xls", "csv", "tsv", "key", "pages", "numbers",
        "json", "yaml", "yml", "toml", "xml", "html", "htm", "org", "rst", "tex", "ipynb", "epub", "eml",
        "py", "js", "ts", "tsx", "jsx", "swift", "kt", "kts", "java", "go", "rs", "c", "h", "cc", "cpp", "hpp", "m", "mm",
        "rb", "php", "sh", "zsh", "bash", "sql", "lua", "dart", "scala", "cs", "vue", "svelte", "css", "scss", "r", "jl",
    ]

    static func textClass(_ name: String) -> Bool { textExts.contains((name as NSString).pathExtension.lowercased()) }
}

/// 文件源记什么（0.3.9 C1）：目的是知道用户在做什么，不是给磁盘建索引。硬拒绝（IngestDeny.denied）之外再过这一层：
/// 1. 不进的目录：名字以点开头的、~/Library、依赖 / 构建产物 / 缓存 / 临时目录（skipDirs）、应用包等 bundle（packageExts）；
/// 2. 只记文档类扩展名（docExts）；扩展名在清单里的目录（.pages / .key / .logicx 等文档包）整个当一个文件记，不往里走；
/// 3. 代码仓库（目录里有 .git——目录，或 git worktree / submodule 的指针文件）只记仓库根一条 file.dir_meta{zone: repo}，不往里走，源代码不逐个记；
/// 4. 一个目录里图片 / 音频 / 视频（mediaExts）多于 mediaDirCap 个（解包出来的 drawable、渲染贴图、截图堆）不逐个记，只记一条 file.dir_meta{zone: media}。
/// Core 侧 core/src/pam/ingest/hygiene.py 有同一份清单（清理已入库的、挡旧版客户端），test_ingest_hygiene.py 对两边做逐项比对，改一边要改另一边。
enum IngestFileRules {
    /// 不进也不记的目录名（比较时不分大小写）
    static let skipDirs: Set<String> = [
        "node_modules", "bower_components", "jspm_packages", "build", "dist", "target", "deriveddata", "pods", "carthage",
        "venv", "virtualenv", "site-packages", "__pycache__", "__macosx", "cache", "caches", "tmp", "temp", "logs", "pkg",
        "_actions", "_temp", "_tool", "_diag",  // GitHub Actions runner 的 _work 下：下载的 action、upload-artifact 暂存、工具缓存、日志
    ]

    /// 应用包及其它不该往里看的 bundle（按目录扩展名，不分大小写）
    static let packageExts: Set<String> = [
        "app", "photoslibrary", "photolibrary", "migratedphotolibrary", "aplibrary", "musiclibrary", "tvlibrary", "imovielibrary",
        "theater", "bundle", "framework", "xcarchive", "xcodeproj", "xcworkspace", "xcassets", "playground", "dsym", "kext",
        "plugin", "appex", "lproj", "nib", "storyboardc", "mlmodelc", "docset", "prefpane", "saver", "qlgenerator", "sparsebundle",
    ]

    /// 记的扩展名（小写）。文档 / 表格 / 演示 / PDF 与电子书 / 文本与笔记 / 网页存档与邮件 / 图片 / 音频 / 视频 / 压缩包与镜像 / 设计、三维与剪辑工程
    static let docExts: Set<String> = [
        "doc", "docx", "docm", "dot", "dotx", "odt", "rtf", "rtfd", "pages", "wps", "tex",
        "xls", "xlsx", "xlsm", "xlsb", "ods", "numbers", "csv", "tsv", "et",
        "ppt", "pptx", "pptm", "pps", "ppsx", "odp", "key", "dps",
        "pdf", "epub", "mobi", "azw3",
        "txt", "text", "md", "markdown", "mdx", "rst", "org", "ipynb", "srt", "xmind", "opml", "drawio",
        "html", "htm", "mhtml", "webarchive", "eml", "msg",
        "jpg", "jpeg", "png", "gif", "heic", "heif", "webp", "tif", "tiff", "bmp", "svg", "dng", "cr2", "cr3", "nef", "arw",
        "mp3", "m4a", "wav", "aac", "flac", "ogg", "opus", "aiff", "amr",
        "mp4", "mov", "m4v", "mkv", "avi", "webm", "wmv", "flv", "mpg", "mpeg",
        "zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst", "dmg", "iso",
        "psd", "psb", "ai", "sketch", "fig", "xd", "indd", "afdesign", "afphoto", "blend", "c4d", "fbx", "stl", "step", "stp",
        "dwg", "dxf", "3mf", "glb", "gltf", "usdz", "prproj", "aep", "drp", "fcpxml", "fcpbundle", "logicx", "band",
    ]

    /// docExts 里的图片 / 音频 / 视频：一个目录多于 mediaDirCap 个就折成一条
    static let mediaExts: Set<String> = [
        "jpg", "jpeg", "png", "gif", "heic", "heif", "webp", "tif", "tiff", "bmp", "svg", "dng", "cr2", "cr3", "nef", "arw",
        "mp3", "m4a", "wav", "aac", "flac", "ogg", "opus", "aiff", "amr",
        "mp4", "mov", "m4v", "mkv", "avi", "webm", "wmv", "flv", "mpg", "mpeg",
    ]

    static let mediaDirCap = 20

    static func ext(_ name: String) -> String { (name as NSString).pathExtension.lowercased() }

    static func media(_ name: String) -> Bool { mediaExts.contains(ext(name)) }

    /// 隐藏的、Office 打开文档时留的锁文件（~$报告.docx）
    static func hidden(_ name: String) -> Bool { name.hasPrefix(".") || name.hasPrefix("~$") }

    static func docName(_ name: String) -> Bool { !hidden(name) && docExts.contains(ext(name)) }

    /// .key 既是 Keynote 也是私钥的常见扩展名：普通文件小于这个字节数的当密钥，不记（Keynote 文稿远大于它）
    static let minKeynoteBytes: Int64 = 32 * 1024

    static func tinyKey(_ name: String, size: Int64, isDir: Bool) -> Bool { !isDir && ext(name) == "key" && size < minKeynoteBytes }

    /// 这个目录不进也不记。atHome = 它直接在家目录下（只有那一层的 Library 算）
    static func skipDir(_ name: String, atHome: Bool) -> Bool {
        if hidden(name) || (atHome && name == "Library") { return true }
        return skipDirs.contains(name.lowercased()) || packageExts.contains(ext(name))
    }

    /// 家目录之下的相对路径段（最后一段是文件或目录自己）走不走得到：中间任何一层是不进的目录或文档包就走不到
    static func reachable(_ rel: [Substring]) -> Bool {
        for (i, c) in rel.dropLast().enumerated() where skipDir(String(c), atHome: i == 0) || docExts.contains(ext(String(c))) { return false }
        return true
    }
}
