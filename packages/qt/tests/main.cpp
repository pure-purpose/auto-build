#include "benchmark.h"
#include <QApplication>
#include <QSqlDatabase>
#include <QSslSocket>
#include <QWidget>
#ifdef TEST_QUICK
#include <QQmlApplicationEngine>
#endif

int main(int argc, char **argv) {
    QApplication app(argc, argv);
    QWidget widget;
    auto db = QSqlDatabase::addDatabase("QSQLITE");
    db.setDatabaseName(":memory:");
    if (!db.open()) return 1;
    if (!QSslSocket::supportsSsl()) return 2;
#ifdef TEST_QUICK
    QQmlApplicationEngine engine;
    engine.loadFromModule("Smoke", "Main");
    if (engine.rootObjects().isEmpty()) return 3;
#endif
    return app.arguments().contains(QStringLiteral("--benchmark")) ? benchmark() : 0;
}
