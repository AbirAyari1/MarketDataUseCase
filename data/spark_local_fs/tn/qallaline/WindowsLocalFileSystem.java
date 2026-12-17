package tn.qallaline;

import org.apache.hadoop.fs.LocalFileSystem;
import org.apache.hadoop.fs.Path;
import org.apache.hadoop.fs.RawLocalFileSystem;
import org.apache.hadoop.fs.permission.FsPermission;

/**
 * Système de fichiers local de Spark sous Windows, sans « chmod ».
 *
 * Hadoop règle les permissions de chaque fichier créé. Sans NativeIO (hadoop.dll 3.3.6 face à Hadoop 3.5), il lance
 * winutils.exe à chaque fois (0,1 à 1 s) : avec des dizaines de fichiers de checkpoint par micro-batch, un batch
 * prenait plus d'une minute. Sur un poste de dev, les droits hérités du dossier suffisent.
 */
public class WindowsLocalFileSystem extends LocalFileSystem {
    public WindowsLocalFileSystem() {
        super(new RawLocalFileSystem() {
            @Override
            public void setPermission(Path path, FsPermission permission) {
                // volontairement vide
            }
        });
    }
}
