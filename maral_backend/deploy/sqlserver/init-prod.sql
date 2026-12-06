-- Production database bootstrap. Run once with the SA login by the `db-init` compose service:
--   sqlcmd -C -S sqlserver -U sa -b -i /init/init-prod.sql -v DB_NAME=maral APP_PASSWORD=... MIGRATE_PASSWORD=...
-- Idempotent. Passwords must not contain a single quote (they are interpolated into T-SQL by sqlcmd).
--
-- Two logins, least privilege:
--   maral_migrate  db_owner      used ONLY by the one-shot `migrate` service (needs DDL)
--   maral_app      read + write  used by web / worker / beat / watchdog; cannot alter schema, cannot drop tables
SET NOCOUNT ON;
IF DB_ID(N'$(DB_NAME)') IS NULL
    CREATE DATABASE [$(DB_NAME)] COLLATE Latin1_General_100_CI_AS_SC;   -- CI collation: the code assumes it (tests/integration)
GO
ALTER DATABASE [$(DB_NAME)] SET READ_COMMITTED_SNAPSHOT ON WITH ROLLBACK IMMEDIATE;  -- readers never block writers
ALTER DATABASE [$(DB_NAME)] SET PAGE_VERIFY CHECKSUM;
ALTER DATABASE [$(DB_NAME)] SET RECOVERY FULL;   -- enables point-in-time restore: REQUIRES the 15-minute log backups in backup.sh
GO
USE [master];
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'maral_app')
    CREATE LOGIN [maral_app] WITH PASSWORD = N'$(APP_PASSWORD)', CHECK_POLICY = ON, CHECK_EXPIRATION = OFF, DEFAULT_DATABASE = [$(DB_NAME)];
ELSE
    ALTER LOGIN [maral_app] WITH PASSWORD = N'$(APP_PASSWORD)';
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'maral_migrate')
    CREATE LOGIN [maral_migrate] WITH PASSWORD = N'$(MIGRATE_PASSWORD)', CHECK_POLICY = ON, CHECK_EXPIRATION = OFF, DEFAULT_DATABASE = [$(DB_NAME)];
ELSE
    ALTER LOGIN [maral_migrate] WITH PASSWORD = N'$(MIGRATE_PASSWORD)';
GO
USE [$(DB_NAME)];
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'maral_app')     CREATE USER [maral_app] FOR LOGIN [maral_app];
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'maral_migrate') CREATE USER [maral_migrate] FOR LOGIN [maral_migrate];
ALTER ROLE db_datareader ADD MEMBER [maral_app];
ALTER ROLE db_datawriter ADD MEMBER [maral_app];
ALTER ROLE db_owner      ADD MEMBER [maral_migrate];
GO
