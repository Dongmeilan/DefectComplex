import ch.uzh.ifi.seal.changedistiller.ChangeDistiller;
import ch.uzh.ifi.seal.changedistiller.distilling.Distiller;
import ch.uzh.ifi.seal.changedistiller.distilling.FileDistiller;
import ch.uzh.ifi.seal.changedistiller.model.entities.SourceCodeChange;
import ch.uzh.ifi.seal.changedistiller.model.classifiers.SignificanceLevel;

import java.io.File;
import java.util.List;

public class CDMain {
    public static void main(String[] args) {
        try {
            File oldFile = new File(args[0]);
            File newFile = new File(args[1]);
            FileDistiller distiller = ChangeDistiller.createFileDistiller(ChangeDistiller.Language.JAVA);
            distiller.extractClassifiedSourceCodeChanges(oldFile, newFile);

            List<SourceCodeChange> changes = distiller.getSourceCodeChanges();

            if (changes == null) {
                return;
            }

            System.err.println("[CDMAIN] changes.size=" + changes.size());

            if (changes.isEmpty()) {
                System.out.println("NO_CHANGES_EMPTY");
                return;
            }

            for (SourceCodeChange change : changes) {
                String type = change.getChangeType().toString();
                SignificanceLevel sig = change.getSignificanceLevel();
                String entity = change.getChangedEntity().toString();
                System.out.println("TYPE=" + type + " | SIGNIFICANCE=" + sig + " | ENTITY=" + entity);
            }
        } catch (Exception e) {
            System.err.println("[CDMAIN_EXCEPTION]");
            e.printStackTrace();
            System.exit(2);
        }
    }
}
