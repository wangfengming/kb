package cn.kb.documents;

import cn.kb.common.HttpError;
import cn.kb.common.Settings;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.DigestInputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.Locale;
import java.util.Set;
import org.springframework.stereotype.Component;
import org.springframework.web.multipart.MultipartFile;

@Component
public class DocumentStorage {
    private static final Set<String> EXTENSIONS = Set.of(".pdf", ".docx", ".pptx", ".xlsx", ".xlsm",
        ".md", ".markdown", ".txt", ".csv", ".html", ".htm");
    private final Path files;
    private final Path temp;

    public DocumentStorage(Settings settings) throws IOException {
        Path base = settings.dataDir().toAbsolutePath().normalize();
        files = Files.createDirectories(base.resolve("files"));
        temp = Files.createDirectories(base.resolve("tmp"));
    }

    record Staged(Path path, String name, String mime, long size, String hash, String suffix)
            implements AutoCloseable {
        @Override
        public void close() throws IOException {
            Files.deleteIfExists(path);
        }
    }

    Staged stage(MultipartFile file) throws IOException {
        String name = file.getOriginalFilename();
        if (name == null || name.isEmpty()) name = "未命名";
        String suffix = extension(name);
        if (".xls".equals(suffix)) throw new HttpError(415, "请另存为 .xlsx 后上传");
        if (!EXTENSIONS.contains(suffix)) {
            throw new HttpError(415, "不支持的文件类型：" + (suffix.isEmpty() ? "未知" : suffix));
        }
        if (file.isEmpty()) throw new HttpError(400, "空文件");
        Path path = Files.createTempFile(temp, "upload-", ".part");
        return copy(file, name, path, suffix);
    }

    private Staged copy(MultipartFile file, String name, Path path, String suffix) throws IOException {
        MessageDigest digest = sha256();
        try (var input = new DigestInputStream(file.getInputStream(), digest)) {
            long size = Files.copy(input, path, StandardCopyOption.REPLACE_EXISTING);
            String mime = file.getContentType() == null ? "" : file.getContentType();
            return new Staged(path, name, mime, size, HexFormat.of().formatHex(digest.digest()), suffix);
        } catch (IOException | RuntimeException error) {
            Files.deleteIfExists(path);
            throw error;
        }
    }

    void save(Staged staged, String key) throws IOException {
        Files.move(staged.path(), path(key), StandardCopyOption.ATOMIC_MOVE,
            StandardCopyOption.REPLACE_EXISTING);
    }

    Path path(String key) {
        if (!key.matches("[a-f0-9]{64}(-[a-f0-9]{32})?\\.[a-z0-9]+")) {
            throw new IllegalStateException("原文件存储键无效");
        }
        return files.resolve(key);
    }

    static String extension(String name) {
        String file = name.substring(Math.max(name.lastIndexOf('/'), name.lastIndexOf('\\')) + 1);
        int dot = file.lastIndexOf('.');
        return dot <= 0 || dot == file.length() - 1 ? "" : file.substring(dot).toLowerCase(Locale.ROOT);
    }

    private static MessageDigest sha256() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException error) {
            throw new IllegalStateException(error);
        }
    }
}
